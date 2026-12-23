"""Output type discovery and startup validation (ticket 01: A01, A10)."""
from dataclasses import replace
from typing import Annotated, Literal, Mapping, NamedTuple, TypedDict
from unittest import TestCase

from pydantic import BaseModel, ConfigDict, Field, RootModel, with_config

from fastapi.testclient import TestClient

from app.bootstrap import application
from app.extensions import OutputType, ReadOnly, RunHooks, tool_policy
from app.main import create_app
from support.output_aliases import SharedMaps, SharedRows, StrictSharedRows
from support.runs import model_environment, model_stream, replay, wait_run, with_model


class OutputTypeHttpTests(TestCase):
    def setUp(self):
        self.declared = (
            OutputType(name="device_status", description="设备状态", schema=DeviceStatus),
            OutputType(name="analysis", description="风险分析", schema=Analysis),
        )

    def test_registered_type_is_passed_to_the_run_and_kept_when_it_fails(self):
        import json

        requests, bound = [], []

        def respond(request):
            requests.append(request)
            return model_stream({"content": "ok"}, "stop")

        def bind(run):
            bound.append(run.output_type)
            if run.output_type is not None:
                raise RuntimeError("stop before model")
            return RunHooks()

        business = replace(application, output_types=self.declared, bind=bind)
        with with_model(respond, business=business) as client:
            created = client.post("/api/runs", json={"input": "check", "output_type": "device_status"})
            self.assertEqual(created.status_code, 202)
            self.assertEqual(set(created.json()), {"session_id", "run_id"})
            ids = created.json()
            failed = wait_run(client, ids["run_id"])
            self.assertEqual((failed["status"], failed["output_type"], failed["structured_output"]),
                             ("failed", "device_status", None))
            self.assertEqual(bound, ["device_status"])
            self.assertEqual(requests, [])
            self.assertEqual(client.get(f"/api/sessions/{ids['session_id']}").json()["runs"], [failed])

            plain = client.post("/api/runs", json={"input": "hi", "session_id": ids["session_id"]}).json()
            done = wait_run(client, plain["run_id"])
            self.assertEqual((done["status"], done["output_type"], done["structured_output"]),
                             ("completed", None, None))
            self.assertEqual(bound, ["device_status", None])
            self.assertEqual(len(requests), 1)

            retry = client.post(f"/api/runs/{ids['run_id']}/retry")
            self.assertEqual(retry.status_code, 202)
            retried = wait_run(client, retry.json()["run_id"])
            self.assertEqual((retried["output_type"], retried["status"]), ("device_status", "failed"))
            self.assertEqual(bound[-1], "device_status")
            events = replay(client, ids["session_id"])
            self.assertTrue(all("require_tool_start" not in json.dumps(event) for event in events))

    def test_invalid_output_type_requests_are_rejected_before_admission(self):
        requests = []

        def respond(request):
            requests.append(request)
            return model_stream({"content": "unexpected"}, "stop")

        with with_model(respond, business=replace(application, output_types=self.declared)) as client:
            invalid = (
                {"input": "x", "output_type": "unknown"},
                {"input": "x", "output_type": ""},
                {"input": "x", "output_type": "   "},
                {"input": "x", "output_type": None},
                {"input": "x", "output_type": 1},
                {"input": "x", "output_type": " device_status"},
                {"input": "x", "output_type": "device_status "},
                {"input": "x", "output_type": "device_status", "schema": {"type": "object"}},
            )
            for body in invalid:
                with self.subTest(body=body):
                    self.assertEqual(client.post("/api/runs", json=body).status_code, 422)
            self.assertEqual(client.get("/api/sessions").json(), [])
            self.assertEqual(requests, [])
        with with_model(respond) as client:
            self.assertEqual(client.post("/api/runs", json={"input": "x", "output_type": "device_status"})
                             .status_code, 422)
        self.assertEqual(requests, [])

    def test_retry_rejects_a_retired_output_type_without_creating_a_run(self):
        requests, bound = [], []

        def respond(request):
            requests.append(request)
            return model_stream({"content": "ok"}, "stop")

        def bind(run):
            bound.append(run.output_type)
            if run.output_type is not None:
                raise RuntimeError("stop typed run before model")
            return RunHooks()

        declared = (OutputType(name="device_status", description="设备状态", schema=DeviceStatus),)
        business = replace(application, output_types=declared, bind=bind)
        with model_environment(respond) as database:
            with TestClient(create_app(business=business, database=database)) as client:
                ids = client.post("/api/runs", json={"input": "check", "output_type": "device_status"}).json()
                wait_run(client, ids["run_id"])
                retry = client.post(f"/api/runs/{ids['run_id']}/retry")
                self.assertEqual(retry.status_code, 202)
                retried = wait_run(client, retry.json()["run_id"])
                self.assertEqual((retried["output_type"], retried["status"]), ("device_status", "failed"))
                sid = ids["session_id"]
                before = client.get(f"/api/sessions/{sid}").json()["runs"]
                self.assertEqual(len(before), 2)
            with TestClient(create_app(business=replace(application, bind=lambda run: RunHooks()),
                                       database=database)) as client:
                rejected = client.post(f"/api/runs/{ids['run_id']}/retry")
                self.assertEqual(rejected.status_code, 409)
                self.assertIn("输出类型", rejected.json()["detail"])
                self.assertEqual(client.get(f"/api/sessions/{sid}").json()["runs"], before)
                self.assertEqual(requests, [])

    def test_plain_text_follow_up_keeps_null_type_fields(self):
        requests = []

        def respond(request):
            requests.append(request)
            return model_stream({"content": f"回答{len(requests)}"}, "stop")

        with with_model(respond) as client:
            first = client.post("/api/runs", json={"input": "第一问"}).json()
            a = wait_run(client, first["run_id"])
            second = client.post("/api/runs", json={"input": "追问", "session_id": first["session_id"]}).json()
            b = wait_run(client, second["run_id"])
            history = client.get(f"/api/sessions/{first['session_id']}").json()
            self.assertEqual([run["answer"] for run in history["runs"]], ["回答1", "回答2"])
            for run in (a, b, *history["runs"]):
                self.assertIsNone(run["output_type"])
                self.assertIsNone(run["structured_output"])
            self.assertEqual(client.get(f"/api/runs/{first['run_id']}").json(), a)



class DeviceStatus(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    device_id: str
    alarm_count: int = 0


class Reading(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    value: int


class Analysis(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    readings: list[Reading]
    note: str | None = None
    tags: dict[str, Reading] = {}


class Tree(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    value: int
    children: list["Tree"] = []


Tree.model_rebuild()


class AnnotatedReading(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    reading: Annotated[Reading, "note"]
    readings: tuple[Reading | None, ...] = ()


class LooseReading(BaseModel):
    value: int


class NoExtrasReading(BaseModel):
    model_config = ConfigDict(strict=True)
    value: int


class LooseNested(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    reading: list[LooseReading]


class NoExtrasNested(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    reading: NoExtrasReading | None = None


class DeepLooseNested(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    readings: dict[str, Annotated[tuple[LooseReading, ...], "label"]] = {}


class LoosenedField(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    value: int = Field(default=0, strict=False)


class InvalidDefault(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    count: int = "3"


class InvalidConstraintDefault(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    count: Annotated[int, Field(gt=0)] = 0


class InvalidFactoryDefault(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    count: int = Field(default_factory=lambda: "3")


class InvalidNestedDefault(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    reading: Reading = {"value": "1"}


class ValidDefaults(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    count: int = 0
    note: str | None = None
    tags: list[str] = Field(default_factory=lambda: ["ok"], validate_default=True)


class AliasLeaf(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    count: int


class LooseAliasLeaf(BaseModel):
    count: int


type StrictAliasRows = list[AliasLeaf]
type LooseAliasRows = list[LooseAliasLeaf]
type LooseAliasContainer = dict[str, LooseAliasRows]
type LooseRecursiveAlias = LooseAliasLeaf | list["LooseRecursiveAlias"]
type StrictRecursiveAlias = AliasLeaf | list["StrictRecursiveAlias"]


class DirectLooseReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    rows: LooseAliasLeaf


class NamedAliasReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    rows: LooseAliasRows


class ContainerAliasReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    rows: LooseAliasContainer


class RecursiveAliasReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    rows: LooseRecursiveAlias


class ValidAliasReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    rows: StrictAliasRows


class ValidRecursiveAliasReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    rows: StrictRecursiveAlias


class DynamicDefault(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    total: int
    available: Annotated[int, Field(ge=0)] = Field(default_factory=lambda data: data["total"] - 1)


class ValidatedDynamicDefault(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", validate_default=True)
    total: int
    available: Annotated[int, Field(ge=0)] = Field(default_factory=lambda data: data["total"] - 1)


class FieldValidatedDynamicDefault(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    total: int
    available: Annotated[int, Field(ge=0, validate_default=True)] = Field(
        default_factory=lambda data: data["total"] - 1)


class DynamicDefaultWrongType(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", validate_default=True)
    total: int
    label: int = Field(default_factory=lambda data: str(data["total"]))
class DisabledDynamicDefault(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", validate_default=True)
    total: int
    available: Annotated[int, Field(ge=0)] = Field(
        default_factory=lambda data: data["total"] - 1, validate_default=False)




class SelfField(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    self: str


class AgentStateField(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", populate_by_name=True)
    state: str = Field(alias="_agent_state")


class CustomValue:
    pass


class NonJsonField(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", arbitrary_types_allowed=True)
    value: CustomValue


class ListRoot(RootModel[list[int]]):
    pass


def business_with(*output_types):
    return replace(application, output_types=output_types)


class OutputTypeDiscoveryTests(TestCase):
    def test_registered_types_are_listed_in_declaration_order_without_schemas(self):
        declared = (
            OutputType(name="device_status", description="设备状态", schema=DeviceStatus),
            OutputType(name="analysis", description="风险分析", schema=Analysis),
        )
        with with_model(None, business=business_with(*declared)) as client:
            info = client.get("/api/app").json()
        self.assertEqual(info["output_types"], [
            {"name": "device_status", "description": "设备状态"},
            {"name": "analysis", "description": "风险分析"},
        ])
        self.assertEqual(set(info["output_types"][0]), {"name", "description"})
        self.assertEqual(info["tools"], [])

    def test_default_application_and_independent_registries_do_not_leak(self):
        self.assertEqual(application.output_types, ())
        with with_model(None) as client:
            self.assertEqual(client.get("/api/app").json()["output_types"], [])
        declared = (OutputType(name="risk", description="风险", schema=DeviceStatus),)
        with with_model(None, business=business_with(*declared)) as client:
            self.assertEqual([item["name"] for item in client.get("/api/app").json()["output_types"]],
                             ["risk"])
        with with_model(None) as client:
            self.assertEqual(client.get("/api/app").json()["output_types"], [])

    def test_strict_nested_and_recursive_models_are_accepted(self):
        declared = (
            OutputType(name="tree", description="树", schema=Tree),
            OutputType(name="annotated", description="注解", schema=AnnotatedReading),
        )
        create_app(business=business_with(*declared))

    def test_output_types_must_be_a_tuple_of_declarations(self):
        for invalid in ((DeviceStatus,), [OutputType(name="x", description="x", schema=DeviceStatus)]):
            with self.subTest(invalid=type(invalid).__name__), self.assertRaisesRegex(
                ValueError, r"app\.business\.application\.output_types"
            ):
                create_app(business=replace(application, output_types=invalid))

    def test_duplicate_and_bad_names_point_at_the_declaration_item(self):
        duplicate = (
            OutputType(name="risk", description="风险", schema=DeviceStatus),
            OutputType(name="risk", description="再次", schema=Reading),
        )
        with self.assertRaisesRegex(ValueError, r"output_types\[1\]\.name"):
            create_app(business=business_with(*duplicate))
        for name in ("", "   ", " risk", "risk ", "risk\x00x"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, r"output_types\[0\]\.name"):
                create_app(business=business_with(OutputType(name=name, description="说明", schema=DeviceStatus)))

    def test_description_must_be_non_empty_text(self):
        for description in ("", "   ", "bad\x00text", 3):
            with self.subTest(description=description), self.assertRaisesRegex(
                ValueError, r"output_types\[0\]\.description"
            ):
                create_app(business=business_with(OutputType(name="risk", description=description,
                                                              schema=DeviceStatus)))

    def test_schema_must_be_a_strict_object_model(self):
        for schema in (dict, DeviceStatus.model_construct(), LooseReading, ListRoot, NonJsonField):
            with self.subTest(schema=schema), self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema"):
                create_app(business=business_with(OutputType(name="risk", description="风险", schema=schema)))

    def test_nested_models_must_also_be_strict_and_forbid_extras(self):
        for schema, nested in ((LooseNested, "LooseReading"), (NoExtrasNested, "NoExtrasReading"),
                               (DeepLooseNested, "LooseReading")):
            with self.subTest(schema=schema.__name__), self.assertRaisesRegex(
                ValueError, rf"output_types\[0\]\.schema.*{nested}"
            ):
                create_app(business=business_with(OutputType(name="risk", description="风险", schema=schema)))

    def test_field_level_strict_relaxation_is_rejected(self):
        with self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema.*value"):
            create_app(business=business_with(OutputType(name="risk", description="风险", schema=LoosenedField)))

    def test_declared_defaults_must_match_the_strict_field_declaration(self):
        for schema in (InvalidDefault, InvalidConstraintDefault, InvalidFactoryDefault, InvalidNestedDefault):
            field = "reading" if schema is InvalidNestedDefault else "count"
            with self.subTest(schema=schema.__name__), self.assertRaisesRegex(
                    ValueError, rf"output_types\[0\]\.schema\.{field}.*default"):
                create_app(business=business_with(OutputType(name="risk", description="风险", schema=schema)))

    def test_valid_declared_defaults_and_factories_are_accepted(self):
        create_app(business=business_with(OutputType(name="risk", description="风险", schema=ValidDefaults)))

    def test_named_type_aliases_still_require_strict_closed_nested_models(self):
        for schema in (DirectLooseReference, NamedAliasReference, ContainerAliasReference,
                       RecursiveAliasReference):
            with self.subTest(schema=schema.__name__), self.assertRaisesRegex(
                    ValueError, r"output_types\[0\]\.schema\.rows.*LooseAliasLeaf"):
                create_app(business=business_with(OutputType(name="risk", description="风险", schema=schema)))

    def test_valid_named_and_recursive_aliases_are_accepted(self):
        create_app(business=business_with(OutputType(name="risk", description="风险", schema=ValidAliasReference)))
        create_app(business=business_with(OutputType(name="risk", description="风险", schema=ValidRecursiveAliasReference)))

    def test_forward_references_use_the_alias_module(self):
        class LooseReport(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            rows: SharedRows

        class StrictReport(LooseReport):
            rows: StrictSharedRows

        with self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema\.rows.*SourceRow"):
            create_app(business=business_with(OutputType(name="risk", description="风险", schema=LooseReport)))
        create_app(business=business_with(OutputType(name="risk", description="风险", schema=StrictReport)))

    def test_field_strictness_inside_a_named_alias_is_checked(self):
        type LooseCount = Annotated[int, Field(strict=False)]

        class Report(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            count: LooseCount

        with self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema\.count.*strict"):
            create_app(business=business_with(OutputType(name="risk", description="风险", schema=Report)))

    def test_mapping_defaults_are_distinct_from_explicit_relaxation(self):
        class Pair(NamedTuple):
            key: str
            value: int

        class Report(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            rows: Mapping[str, Pair]

        type LooseMap = Annotated[dict[str, int], Field(strict=False)]

        class LooseReport(Report):
            rows: list[LooseMap]

        class SharedReport(Report):
            rows: SharedMaps

        create_app(business=business_with(OutputType(name="risk", description="风险", schema=Report)))
        for schema in (LooseReport, SharedReport):
            with self.subTest(schema=schema), self.assertRaisesRegex(
                    ValueError, r"output_types\[0\]\.schema\.rows.*strict"):
                create_app(business=business_with(OutputType(name="risk", description="风险", schema=schema)))

    def test_discriminated_union_checks_its_branches(self):
        class Ready(AliasLeaf):
            kind: Literal["ready"]

        class Pending(AliasLeaf):
            kind: Literal["pending"]

        class LoosePending(BaseModel):
            kind: Literal["pending"]

        class Report(AliasLeaf):
            row: Ready | Pending = Field(discriminator="kind")

        class LooseReport(AliasLeaf):
            row: Ready | LoosePending = Field(discriminator="kind")

        create_app(business=business_with(OutputType(name="risk", description="风险", schema=Report)))
        with self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema\.row.*LoosePending"):
            create_app(business=business_with(OutputType(name="risk", description="风险", schema=LooseReport)))

    def test_literal_values_are_never_evaluated_as_type_references(self):
        called = []

        @tool_policy(ReadOnly())
        def lookup() -> str:
            """Look up a record."""
            called.append(True)
            return "done"

        class Report(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            action: Literal["lookup()"]
            status: Literal["in progress", "done", ""]

        business = business_with(OutputType(name="risk", description="风险", schema=Report))
        create_app(business=replace(business, local_tools=(lookup,)))
        self.assertEqual(called, [])

    def test_zero_argument_factories_also_require_runtime_validation(self):
        class Unchecked(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            available: int = Field(ge=0, default_factory=lambda: 1)

        class Disabled(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid", validate_default=True)
            available: int = Field(ge=0, default_factory=lambda: 1, validate_default=False)

        for schema in (Unchecked, Disabled):
            with self.subTest(schema=schema), self.assertRaisesRegex(
                    ValueError, r"output_types\[0\]\.schema\.available.*validate_default"):
                create_app(business=business_with(OutputType(name="risk", description="风险", schema=schema)))

    def test_nested_typed_dict_requires_effective_strict_and_forbid(self):
        class Row(TypedDict):
            count: int

        @with_config(ConfigDict(title="RowBusiness"))
        class TitledRow(Row):
            pass

        @with_config(ConfigDict(strict=False, extra="forbid"))
        class CoercingRow(Row):
            pass

        @with_config(ConfigDict(strict=True, extra="ignore"))
        class DroppingRow(Row):
            pass

        @with_config(ConfigDict(strict=True, extra="forbid"))
        class StrictRow(Row):
            pass

        def register(row_type):
            class Report(BaseModel):
                model_config = ConfigDict(strict=True, extra="forbid")
                row: row_type

            create_app(business=business_with(OutputType(name="rows", description="行", schema=Report)))

        for row_type in (TitledRow, CoercingRow, DroppingRow):
            with self.subTest(row_type=row_type), self.assertRaisesRegex(
                    ValueError, r"output_types\[0\]\.schema\.row.*(strict|extra)"):
                register(row_type)
        register(Row)
        register(StrictRow)

    def test_nested_typed_dict_static_defaults_respect_constraints(self):
        class Row(TypedDict):
            available: Annotated[int, Field(ge=0, default=-1)]

        class Report(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            row: Row

        with self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema\.row\.available.*default"):
            create_app(business=business_with(OutputType(name="stock", description="库存", schema=Report)))

    def test_nested_typed_dict_factory_requires_runtime_validation(self):
        class Row(TypedDict):
            available: Annotated[int, Field(ge=0, default_factory=lambda: -1)]

        class Report(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            row: Row

        with self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema\.row\.available.*validate_default"):
            create_app(business=business_with(OutputType(name="risk", description="风险", schema=Report)))

    def test_validated_data_default_factories_require_default_validation(self):
        with self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema\.available.*validate_default"):
            create_app(business=business_with(OutputType(name="risk", description="风险", schema=DynamicDefault)))
        create_app(business=business_with(OutputType(name="risk", description="风险", schema=ValidatedDynamicDefault)))
        create_app(business=business_with(OutputType(name="risk", description="风险", schema=FieldValidatedDynamicDefault)))
        self.assertTrue(ValidatedDynamicDefault.model_config["validate_default"])
        with self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema\.available.*validate_default"):
            create_app(business=business_with(OutputType(name="risk", description="风险", schema=DisabledDynamicDefault)))

    def test_sdk_call_reserved_root_fields_are_rejected_at_the_output_type_field(self):
        for schema, field in ((SelfField, "self"), (AgentStateField, "_agent_state")):
            with self.subTest(schema=schema.__name__), self.assertRaisesRegex(
                    ValueError, rf"output_types\[0\]\.schema\.{field}\b.*reserved"):
                create_app(business=business_with(OutputType(name="risk", description="风险", schema=schema)))

    def test_startup_validation_does_not_call_tools_or_model(self):
        called = []

        @tool_policy(ReadOnly())
        def tool() -> str:
            """A tool that must not execute during validation."""
            called.append("tool")
            return "x"

        async def respond(request):
            called.append("model")

        bad = replace(application, output_types=(OutputType(name="risk", description="风险", schema=LooseNested),),
                      local_tools=(tool,))
        with self.assertRaisesRegex(ValueError, r"output_types\[0\]\.schema"):
            with with_model(respond, business=bad):
                self.fail("Invalid output type passed startup validation")
        self.assertEqual(called, [])
