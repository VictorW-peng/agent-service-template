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
  const app = "src/business/App.tsx";
  const page = [app + ":1 -> src/framework/chat/ChatPage"];
  assert.deepEqual(check(app, 'import.meta.glob("./ChatPage.tsx", { base: "../framework/chat", eager: true })'), page);
  assert.deepEqual(check(app, 'import.meta.glob("./ChatPage.tsx", { "base": "/src/framework/chat" })'), page);
  assert.deepEqual(check(app, 'import.meta.glob("./*.tsx", { base: "/src/business" })'), []);
  assert.deepEqual(check(app, 'import.meta.glob("@/framework/chat/ChatP?ge.tsx")', aliases), page);
  assert.deepEqual(check(app, 'import.meta.glob("#/framework/chat/ChatPage.*")', hash), page);
  const viteAliases = [{ find: "~chat", replacement: process.cwd() + "/src/framework/chat" }];
  assert.deepEqual(check(app, 'import.meta.glob("~chat/ChatPage.*")', {}, viteAliases), page);
  assert.deepEqual(check(app, 'import "~chat/ChatPage"', {}, viteAliases), page);
  assert.deepEqual(check(app, 'import.meta.glob(["~chat/Chat*.tsx", "!~chat/Chat*.tsx"])', {}, viteAliases), []);
  assert.ok(check(app, 'import.meta.glob("../../../examples/**/*.md")').length);
  assert.ok(check(app, 'import.meta.glob("./*.json", {base: "../../../examples"})').length);

  for (const [file, source] of [
    ["src/main.tsx", 'import App from "./business/App"'],
    ["src/business/App.tsx", 'export { ChatPage } from "../chat"'],
    ["src/chat/index.ts", 'export * from "../framework/chat"'],
    ["src/framework/chat/hooks/useSession.ts", 'import { createStream } from "../stream"'],
    ["src/framework/chat/stream.ts", 'import { toolKey } from "./types"'],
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
    ["src/framework/chat/stream.ts", 'import "./api"'],
    ["src/framework/chat/stream.ts", 'import "../hooks/useCopy"'],
    ["src/business/App.tsx", 'export { Run as R } from "../framework/chat/types"'],
    ["tests/business/x.ts", 'import "../framework/host"'],
    ["tests/framework/x.ts", 'import "../../../examples/demo"'],
  ]) {
    const errors = check(file, source);
    assert.equal(errors.length, 1, file + " " + source);
    assert.ok(errors[0].startsWith(file + ":1 -> "));
  }
}
