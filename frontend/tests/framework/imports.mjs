import assert from "node:assert/strict";

export function checkFixtures(check) {
  const aliases = { paths: { "@/*": [process.cwd() + "/src/*"] } };
  assert.deepEqual(check("src/business/App.tsx", 'import "@/framework/chat/types"', aliases),
    ["src/business/App.tsx:1 -> src/framework/chat/types"]);
  const hash = { paths: { "#/*": [process.cwd() + "/src/*"] } };
  assert.deepEqual(check("src/business/App.tsx", 'import type { Run } from "#/framework/chat/types"', hash),
    ["src/business/App.tsx:1 -> src/framework/chat/types"]);
  assert.deepEqual(check("src/business/App.tsx", 'import { ChatPage } from "#/framework/chat"', hash), []);
  const hook = "src/framework/hooks/useCopy.ts";
  assert.ok(check(hook, 'import.meta.glob("../chat/**/*.tsx")').includes(hook + ":1 -> src/framework/chat/ChatPage"));
  assert.deepEqual(check(hook, 'import.meta.glob(["../chat/Chat*.tsx", "!../chat/Chat*.tsx"])'), []);
  assert.deepEqual(check(hook, 'import.meta.glob(["/src/framework/chat/ChatPage.tsx"], { eager: true })'),
    [hook + ":1 -> src/framework/chat/ChatPage"]);

  for (const [file, source] of [
    ["src/main.tsx", 'import App from "./business/App"'],
    ["src/business/App.tsx", 'export { ChatPage } from "../chat"'],
    ["src/chat/index.ts", 'export * from "../framework/chat"'],
    ["src/business/App.tsx", 'import type { ChatOptions } from "../framework/chat/index"'],
  ]) assert.deepEqual(check(file, source), []);

  for (const [file, source] of [
    ["src/business/App.tsx", 'import "/src/business/../framework/chat/types"'],
    ["src/framework/hooks/useCopy.ts", 'import "/src/framework/hooks/../chat"'],
    ["src/framework/chat/types.ts", 'export * from "../../business/App"'],
    ["src/framework/api/client.ts", 'import type { Run } from "../chat/types"'],
    ["src/framework/hooks/useCopy.ts", 'import("../chat")'],
    ["src/framework/components/Modal.tsx", 'type X = import("../chat/types").Run'],
    ["src/framework/chat/hooks/state.ts", 'import "../components/Outline"'],
    ["src/business/App.tsx", 'export { Run as R } from "../framework/chat/types"'],
    ["tests/business/x.ts", 'import "../framework/host"'],
    ["tests/framework/x.ts", 'import "../../../examples/demo"'],
  ]) {
    const errors = check(file, source);
    assert.equal(errors.length, 1, file + " " + source);
    assert.ok(errors[0].startsWith(file + ":1 -> "));
  }
}
