import assert from "node:assert/strict";

export function checkFixtures(check) {
  const host = "src/main.tsx";
  const mod = "../frontend-module";
  const core = mod + "/core/api.ts";
  const page = mod + "/components/ChatPage.tsx";
  const renderer = mod + "/renderers/index.ts";
  function reject(file, source, ...options) {
    const errors = check(file, source, ...options);
    assert.ok(errors.length && errors.every(e => e.startsWith(file + ":1 -> ")), file + " " + source);
  }
  for (const name of ["antd", "@ant-design/icons", "react-markdown", "other-ui", "./internal.css",
    "../style.css", "../components/ChatPage", "../renderers", "../../test-host/src/main", "../index"]) {
    reject(core, 'import "' + name + '"');
  }
  for (const file of [page, renderer, mod + "/index.ts"]) {
    for (const banned of ["antd", "antd/es/input", "@ant-design/icons", "react-markdown"]) {
      reject(file, 'import "' + banned + '"');
    }
  }
  for (const file of [host, core, page, renderer, "tests/framework/x.ts"]) {
    reject(file, 'export * from "../../../examples/demo"');
    reject(file, 'import.meta.glob("../../../examples/**/*.md")');
    reject(file, 'import.meta.glob("./*.json", {base: "../../../examples"})');
  }
  reject(mod + "/core/view.tsx", 'export function View() { return <button/>; }');
  reject(host, 'import "../../frontend-module/core"');
  reject(page, 'import("../renderers")');
  reject(renderer, 'export { ChatProvider } from "../core"');
  reject(renderer, 'type X = import("../components/ChatPage").X');
  reject(core, 'import.meta.glob("../components/**/*.tsx")');
  reject(core, 'import.meta.glob("./*.tsx", { base: "../components" })');
  reject(core, 'import.meta.glob("./*.tsx", { "base": "/../frontend-module/components" })');
  reject(core, 'import "/../frontend-module/core/../components/ChatPage"');
  for (const alias of ["@", "#"]) {
    const paths = { paths: { [alias + "/*"]: [process.cwd() + "/" + mod + "/*"] } };
    reject(core, 'import type { X } from "' + alias + '/components/ChatPage"', paths);
    reject(core, 'import.meta.glob("' + alias + '/components/ChatP?ge.tsx")', paths);
  }
  const aliases = [{ find: "~ui", replacement: process.cwd() + "/" + mod + "/components" }];
  reject(core, 'import.meta.glob("~ui/ChatPage.*")', {}, aliases);
  reject(core, 'import "~ui/ChatPage"', {}, aliases);
  assert.deepEqual(check(core, 'import.meta.glob(["~ui/Chat*.tsx", "!~ui/Chat*.tsx"])', {}, aliases), []);
  for (const [file, source] of [
    [host, 'import { ChatPage } from "../../frontend-module"'],
    [page, 'import { ChatGate } from "../core"'],
    [renderer, 'import { type ToolRenderer } from "../core"'],
    [renderer, 'import type { OutputRenderer, ToolRenderer } from "../core"'],
    [core, 'import { useContext } from "react"'],
    [core, 'import { createStream } from "./stream"'],
  ]) assert.deepEqual(check(file, source), []);
}
