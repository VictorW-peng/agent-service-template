ERROR_CODE_LIMIT = 64


class OperationNotExecuted(Exception):
    def __init__(self, kind, receipt=None):
        self.kind = kind
        self.receipt = receipt
        super().__init__({
            "rejected": "用户已拒绝本次操作。",
            "expired": "本次操作确认已过期。",
            "changed": "操作条件已变化，请重新核对。",
            "unnecessary": "目标已达成，无需再执行。",
            "verification_failed": "无法核实本次操作，已阻止执行。",
            "write_blocked": "本轮已禁止后续业务写入。",
            "already_completed": "原操作已完成，本次未重复提交。",
            "upstream_rejected": "业务系统已拒绝本次写入。",
            "not_sent": "已核实本次写入未发出。",
            "unknown": "写入结果尚不明确，请人工核实，勿重复提交。",
            "nested": "业务事务或工具调用内不能嵌套发起该操作。",
        }[kind])


class ConfirmationConflict(Exception):
    pass


class Missing(LookupError):
    pass


class ContextChanged(Exception):
    pass


class OutputTypeUnavailable(Exception):
    pass


class StorageError(Exception):
    pass


class DatabaseUnavailable(StorageError):
    pass


class AdmissionUnconfirmed(DatabaseUnavailable):
    def __init__(self, ids):
        self.ids = ids
        super().__init__("Admission commit not confirmed")


class Busy(Exception):
    def __init__(self, active_run_id):
        self.active_run_id = active_run_id
        super().__init__(active_run_id)


class BusinessFailure(Exception):
    """Override these constants on a subclass. Exception details stay private."""

    code = "business_error"
    public_message = "业务处理失败。"


class AccessDenied(BusinessFailure):
    code = "access_denied"
    public_message = "无权访问。"


class ObjectDenied(AccessDenied):
    code = "object_denied"
    public_message = "无权访问该业务对象。"


class AccessUnavailable(BusinessFailure):
    code = "access_unavailable"
    public_message = "暂时无法核验权限，请稍后再试。"


class AgentStopped(Exception):
    pass


class BudgetExceeded(BusinessFailure):
    code = "agent_error"
    public_message = "本次任务已达到执行限制，请缩小问题范围后重试。"


class AuditUnavailable(BusinessFailure):
    code = "agent_error"
    public_message = "暂时无法执行该操作。"


KNOWLEDGE_MESSAGES = {
    "empty": "未找到匹配资料。",
    "denied": "无权查阅部分资料。",
    "access_unavailable": "暂时无法核验资料访问权限。",
    "timeout": "知识检索超时。",
    "unavailable": "知识服务不可用或返回异常。",
    "disabled": "知识库已停用。",
    "invalid_binding": "知识库绑定已失效。",
    "not_queried": "尚未查询必查知识库。",
}


class RequiredKnowledgeUnavailable(Exception):
    def __init__(self, statuses):
        self.statuses = frozenset(statuses)


class IncompleteModelReply(RuntimeError):
    pass


class ContextCapacityExceeded(RuntimeError):
    pass


class HookConfigurationError(Exception):
    code = "callback_invalid"
    public_message = "保存后回调必须是可接收一个结果的异步函数。"


class ThinkingPolicyError(HookConfigurationError):
    code = "thinking_policy_invalid"
    public_message = "本次思考策略无效或模型路由不支持，请检查后端配置。"


class HookConflict(HookConfigurationError):
    code = "callback_conflict"
    public_message = "after_saved 和 after_result 不能同时绑定，请只保留一种保存后回调。"


class HookIncompatible(HookConfigurationError):
    code = "callback_incompatible"
    public_message = "结构化运行不支持 after_saved，请改用 after_result 统一结果回调。"


class OutputConflict(Exception):
    pass


def valid_public_text(value, *, allow_blank=False):
    return (isinstance(value, str) and (allow_blank or bool(value.strip())) and "\x00" not in value
            and all(not 0xD800 <= ord(char) <= 0xDFFF for char in value))


class ModelRequestRejected(Exception):
    pass


class ModelAccessDenied(Exception):
    pass


def failure(error):
    if isinstance(error, BusinessFailure):
        code, message = type(error).code, type(error).public_message
        if not valid_public_text(code) or len(code) > ERROR_CODE_LIMIT:
            code = BusinessFailure.code
        return code, message if valid_public_text(message) else BusinessFailure.public_message
    if isinstance(error, RequiredKnowledgeUnavailable):
        reasons = "".join(message for status, message in KNOWLEDGE_MESSAGES.items() if status in error.statuses)
        return "agent_error", reasons + "必查知识库未查成功，无法生成结构化结果。"
    if isinstance(error, TimeoutError):
        return "timeout", "本次请求超时。"
    if isinstance(error, ContextCapacityExceeded):
        return "context_capacity_exceeded", "输入超出模型窗口，请缩小本次问题或资料范围，并核对模型窗口配置。"
    if isinstance(error, ModelRequestRejected):
        return "agent_error", "模型端点拒绝了请求，请检查生成参数和工具定义。"
    if isinstance(error, ModelAccessDenied):
        return "model_access_denied", "模型服务拒绝访问，请检查后端 API Key 和模型权限。"
    if isinstance(error, IncompleteModelReply):
        return "incomplete_reply", "模型回答未完整结束，请重新提问。"
    if isinstance(error, HookConfigurationError):
        return error.code, error.public_message
    if isinstance(error, OutputTypeUnavailable):
        return "output_type_unavailable", "输出类型当前不可用。"
    return "agent_error", "Agent 运行失败，请检查模型端点、凭据及工具支持。"
