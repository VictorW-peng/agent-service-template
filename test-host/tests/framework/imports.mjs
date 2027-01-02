import assert from "node:assert/strict";

export function checkFixtures(check, helpers) {
  const host = "src/main.tsx";
  const mod = "../frontend-module";
  const core = mod + "/core/api.ts";
  const page = mod + "/components/ChatPage.tsx";
  const renderer = mod + "/renderers/index.ts";
  function reject(file, source, ...options) {
    const errors = check(file, source, ...options);
    assert.ok(errors.length && errors.every(e => e.startsWith(file + ":1 -> ")), file + " " + source);
  }
  for (const name of ["antd", "@ant-design/icons", "react-markdown", "other-ui", "clsx", "./internal.css",
    "../style.css", "../components/ChatPage", "../renderers", "../../test-host/src/main", "../index"]) {
    reject(core, 'import "' + name + '"');
  }
  for (const file of [page, renderer, mod + "/index.ts"]) {
    for (const banned of ["antd", "antd/es/input", "@ant-design/icons", "react-markdown"]) {
      reject(file, 'import "' + banned + '"');
    }
    for (const undeclared of ["lodash-es", "lodash-es/debounce", "@acme/ui/button", "unlisted/style.css", "node:fs", "https://cdn.example.invalid/x.js"]) {
      reject(file, 'import "' + undeclared + '"');
    }
    reject(file, 'const x = import("unlisted-pkg/sub")');
    reject(file, 'const x = require("unlisted-pkg")');
    reject(file, 'export { x } from "unlisted-pkg"');
    reject(file, 'import type { ButtonProps } from "antd"');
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
    [page, 'import clsx from "clsx"'],
    [page, 'const k = [import("katex"), import("katex/dist/katex.min.css")]'],
    [page, 'const p = import("prismjs/components/prism-typescript.js")'],
    [page, 'import type { Foo } from "type-only-unlisted"'],
    [page, 'type K = typeof import("katex")'],
    [renderer, 'import { type ToolRenderer } from "../core"'],
    [renderer, 'import type { OutputRenderer, ToolRenderer } from "../core"'],
    [core, 'import { useContext } from "react"'],
    [core, 'import { createStream } from "./stream"'],
  ]) assert.deepEqual(check(file, source), []);

  const collected = new Set();
  assert.deepEqual(
    check(
      page,
      [
        'import { useState } from "react";',
        'import { createPortal } from "react-dom";',
        'import "@acme/ui/button";',
        'import type { OnlyType } from "only-type-pkg";',
        'type M = typeof import("mermaid")["default"];',
        'void import("katex/dist/katex.min.css");',
      ].join("\n"),
      undefined,
      undefined,
      { declaredDependencies: new Set(["@acme/ui", "katex"]), runtimePackages: collected },
    ),
    [],
  );
  assert.deepEqual([...collected].sort(), ["@acme/ui", "katex", "react", "react-dom"]);

  if (!helpers) return;
  const { barePackageName, checkCss, checkDependenciesManifest } = helpers;

  for (const [input, expected] of [
    ["clsx", "clsx"],
    ["prismjs/components/prism-typescript.js", "prismjs"],
    ["katex/dist/katex.min.css", "katex"],
    ["katex/dist/katex.min.css?inline", "katex"],
    ["@scope/pkg", "@scope/pkg"],
    ["@scope/pkg/sub/file.js", "@scope/pkg"],
    ["@ant-design/icons/es/icons/HomeOutlined", "@ant-design/icons"],
    ["./style.css", null],
    ["../core", null],
    ["/assets/logo.svg", null],
    ["#internal/sub", null],
    ["node:fs", null],
    ["https://example.invalid/a.js", null],
    ["@scope", null],
    ["", null],
  ]) {
    assert.equal(barePackageName(input), expected, input);
  }

  const cssPackages = new Set();
  assert.deepEqual(
    checkCss(
      mod + "/style.css",
      [
        '/* @import "ignored-pkg/a.css"; */',
        '@import "./tokens.css";',
        '@import url("https://example.invalid/font.css");',
        '@import "katex/dist/katex.min.css";',
        '@import url("prismjs/themes/prism.css");',
      ].join("\n"),
      new Set(["katex", "prismjs"]),
      cssPackages,
    ),
    [],
  );
  assert.deepEqual([...cssPackages].sort(), ["katex", "prismjs"]);
  assert.deepEqual(
    checkCss(
      mod + "/style.css",
      '@import "unlisted-ui/dist/index.css";\n@import "antd/dist/reset.css";',
      new Set(["katex"]),
    ),
    [
      mod + "/style.css:1 -> unlisted-ui/dist/index.css",
      mod + "/style.css:2 -> antd/dist/reset.css",
    ],
  );

  const validManifest = {
    dependencies: ["clsx", "katex"],
    devDependencies: ["@types/katex"],
  };
  const validHostPkg = {
    dependencies: { clsx: "^2.1.1", katex: "^0.16.21", react: "19.2.5", "react-dom": "19.2.5" },
    devDependencies: { "@types/katex": "^0.16.7", "@types/react": "19.2.7", typescript: "6.0.3" },
  };
  const validRuntime = new Set(["clsx", "katex", "react", "react-dom"]);
  assert.deepEqual(checkDependenciesManifest(validManifest, validHostPkg, validRuntime), []);

  function expectManifestError(manifest, hostPkg, runtime, pattern, label) {
    const errors = checkDependenciesManifest(manifest, hostPkg, runtime);
    assert.ok(errors.some(e => pattern.test(e)), `${label}: expected ${pattern}, got ${JSON.stringify(errors)}`);
  }

  // Undeclared runtime package import in frontend-module
  expectManifestError(
    validManifest,
    validHostPkg,
    new Set(["clsx", "katex", "mermaid", "react"]),
    /missing runtime dependency "mermaid"/,
    "undeclared runtime dependency",
  );
  // Unused stale package left in dependencies.json
  expectManifestError(
    validManifest,
    validHostPkg,
    new Set(["clsx", "react"]),
    /unused dependency "katex"/,
    "unused stale dependency",
  );
  // Unsorted arrays
  expectManifestError(
    { dependencies: ["katex", "clsx"], devDependencies: ["@types/katex"] },
    validHostPkg,
    validRuntime,
    /must be sorted/,
    "unsorted dependencies",
  );
  expectManifestError(
    { dependencies: ["clsx", "katex"], devDependencies: ["@types/prismjs", "@types/katex"] },
    { ...validHostPkg, devDependencies: { ...validHostPkg.devDependencies, "@types/prismjs": "^1.0.0" } },
    validRuntime,
    /must be sorted/,
    "unsorted devDependencies",
  );
  // Duplicate entries
  expectManifestError(
    { dependencies: ["clsx", "clsx", "katex"], devDependencies: ["@types/katex"] },
    validHostPkg,
    validRuntime,
    /duplicate package "clsx"/,
    "duplicate dependency",
  );
  // Host-provided packages forbidden in dependencies.json
  for (const hostPkgName of ["react", "react-dom", "@types/react", "@types/react-dom"]) {
    expectManifestError(
      { dependencies: ["clsx", "katex", hostPkgName].sort(), devDependencies: ["@types/katex"] },
      validHostPkg,
      validRuntime,
      /host-provided package/,
      `host package ${hostPkgName} in dependencies`,
    );
    expectManifestError(
      { dependencies: ["clsx", "katex"], devDependencies: ["@types/katex", hostPkgName].sort() },
      validHostPkg,
      validRuntime,
      /host-provided package/,
      `host package ${hostPkgName} in devDependencies`,
    );
  }
  // Forbidden UI/markdown packages in dependencies.json
  for (const banned of ["antd", "@ant-design/icons", "react-markdown"]) {
    expectManifestError(
      { dependencies: ["clsx", "katex", banned].sort(), devDependencies: ["@types/katex"] },
      validHostPkg,
      validRuntime,
      /forbidden package/,
      `forbidden package ${banned}`,
    );
  }
  // Invalid package name (subpath) and overlap
  expectManifestError(
    { dependencies: ["clsx", "katex/dist/katex.min.css"], devDependencies: ["@types/katex"] },
    validHostPkg,
    validRuntime,
    /invalid package name/,
    "subpath in manifest",
  );
  expectManifestError(
    { dependencies: ["clsx", "katex"], devDependencies: ["clsx"] },
    { ...validHostPkg, devDependencies: { ...validHostPkg.devDependencies, clsx: "^2.1.1" } },
    validRuntime,
    /appears in both dependencies and devDependencies/,
    "dependency/devDependency overlap",
  );
  // Unexpected top-level key
  expectManifestError(
    { ...validManifest, peerDependencies: ["react"] },
    validHostPkg,
    validRuntime,
    /unexpected top-level key/,
    "unexpected top-level key",
  );
  // test-host/package.json drift: missing dependency, extra dependency, missing host dep, missing devDependency
  expectManifestError(
    validManifest,
    { ...validHostPkg, dependencies: { clsx: "^2.1.1", react: "19.2.5", "react-dom": "19.2.5" } },
    validRuntime,
    /package\.json: missing dependency "katex"/,
    "test-host missing dependency",
  );
  expectManifestError(
    validManifest,
    { ...validHostPkg, dependencies: { ...validHostPkg.dependencies, mermaid: "^11.6.0" } },
    validRuntime,
    /package\.json: unexpected dependency "mermaid"/,
    "test-host unexpected dependency",
  );
  expectManifestError(
    validManifest,
    { ...validHostPkg, dependencies: { clsx: "^2.1.1", katex: "^0.16.21", react: "19.2.5" } },
    validRuntime,
    /package\.json: missing dependency "react-dom"/,
    "test-host missing react-dom",
  );
  expectManifestError(
    validManifest,
    { ...validHostPkg, devDependencies: { typescript: "6.0.3" } },
    validRuntime,
    /package\.json: missing devDependency "@types\/katex"/,
    "test-host missing devDependency",
  );
}
