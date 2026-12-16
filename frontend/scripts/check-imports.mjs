import path from "node:path";
import { existsSync, readFileSync } from "node:fs";
import ts from "typescript";
import { resolveConfig } from "vite";

const root = process.cwd();
const config = ts.readConfigFile("tsconfig.json", ts.sys.readFile);
const { options } = ts.parseJsonConfigFileContent(config.config, ts.sys, root);
const vite = await resolveConfig({}, "build");
const relative = file => path.relative(root, file).split(path.sep).join("/");
const chat = "src/framework/chat";
const api = "src/framework/api";
const files = ["src", "tests"].flatMap(folder => ts.sys.readDirectory(folder).map(relative));

const examples = /^(?:\.\.\/)*(?:(?:backend|frontend)\/)?(?:src\/|tests\/)?examples(?:\/|$)/;

function allowed(file, target) {
  if (examples.test(target)) return false;
  if (file.startsWith("tests/framework/")) return true;
  if (file.startsWith("tests/business/") && target.startsWith("tests/business/")) return true;
  if (file.startsWith("src/business/") || file.startsWith("tests/business/")) {
    return target.startsWith("src/business/") || [api, chat, "src/chat"].includes(target);
  }
  if (file === "src/main.tsx") return ["src/business/App", chat, "src/base.css"].includes(target);
  if (file === "src/chat/index.ts") return [api, chat].includes(target);
  if (!file.startsWith("src/framework/")) return false;
  if (file === chat + "/stream.ts") return target === chat + "/types";
  if (target.startsWith(chat + "/")) {
    if (!file.startsWith(chat + "/")) return false;
    const part = target.split("/")[3];
    if (file.startsWith(chat + "/hooks/")) return ["hooks", "api", "types", "context", "stream"].includes(part);
    if (file.startsWith(chat + "/components/")) return ["components", "hooks", "types", "context"].includes(part);
    return true;
  }
  if (target.startsWith(api + "/")) return file.startsWith(api + "/");
  return target === api || /^src\/framework\/(hooks|components)\//.test(target);
}

function resolvePaths(file, specifier, compilerOptions, aliases, globBase) {
  // '?' is a glob wildcard. A leading '#' can be part of an alias.
  const glob = globBase !== undefined;
  let name = glob ? specifier : specifier.replace(/(?!^)[?#].*$/, "");
  for (const { find, replacement } of aliases) {
    const matches = typeof find === "string" ? name === find || name.startsWith(find + "/") : find.test(name);
    if (!matches) continue;
    name = name.replace(find, replacement);
    if (path.isAbsolute(name)) name = "/" + relative(name);
    break;
  }
  if (!glob) {
    const result = ts.resolveModuleName(name, path.resolve(file), compilerOptions, ts.sys).resolvedModule;
    if (result && !result.isExternalLibraryImport) return [relative(result.resolvedFileName)];
  }
  if (name.startsWith("/")) return [path.posix.normalize(name).slice(1)];
  if (name.startsWith(".")) return [path.posix.join(globBase ?? path.posix.dirname(file), name)];
  // TypeScript resolves concrete module names, but not wildcard imports.
  for (const [key, paths] of Object.entries(compilerOptions.paths ?? {})) {
    const [prefix, suffix] = key.split("*");
    if (suffix === undefined ? name !== key : !name.startsWith(prefix) || !name.endsWith(suffix)) continue;
    const match = suffix === undefined ? "" : name.slice(prefix.length, name.length - suffix.length);
    const base = compilerOptions.baseUrl ?? compilerOptions.pathsBasePath ?? root;
    return paths.map(pattern => relative(path.resolve(base, pattern.replace("*", match))));
  }
  return /^(src|tests|examples|\*\*)\//.test(name) ? [path.posix.normalize(name)] : [];
}

function check(file, source, compilerOptions = options, aliases = vite.resolve.alias) {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest);
  const errors = [];
  function checkTarget(node, resolved) {
    const target = resolved?.replace(/\.[cm]?[jt]sx?$/, "").replace(/\/index$/, "");
    if (target && !allowed(file, target)) {
      const { line } = tree.getLineAndCharacterOfPosition(node.getStart(tree));
      errors.push(`${file}:${line + 1} -> ${target}`);
    }
  }
  function checkGlob(argument, settings) {
    let base = path.posix.dirname(file);
    if (settings && ts.isObjectLiteralExpression(settings)) {
      for (const prop of settings.properties) {
        if (ts.isPropertyAssignment(prop) && prop.name.text === "base" && ts.isStringLiteralLike(prop.initializer)) {
          const value = prop.initializer.text;
          base = value.startsWith("/") ? path.posix.normalize(value).slice(1) : path.posix.join(base, value);
        }
      }
    }
    const patterns = ts.isArrayLiteralExpression(argument) ? argument.elements : [argument];
    const include = [], exclude = [];
    for (const pattern of patterns) {
      if (!ts.isStringLiteralLike(pattern)) continue;
      const negative = pattern.text.startsWith("!");
      const name = negative ? pattern.text.slice(1) : pattern.text;
      for (const glob of resolvePaths(file, name, compilerOptions, aliases, base)) {
        // Reject references even when the optional examples tree isn't present.
        if (!negative && examples.test(glob)) checkTarget(pattern, glob);
        else (negative ? exclude : include).push(glob);
      }
    }
    for (const candidate of files) {
      const matches = glob => path.posix.matchesGlob(candidate, glob);
      if (candidate !== file && include.some(matches) && !exclude.some(matches)) checkTarget(argument, candidate);
    }
  }
  function visit(node) {
    let literal;
    if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) literal = node.moduleSpecifier;
    if (ts.isImportTypeNode(node)) literal = node.argument.literal;
    if (ts.isExternalModuleReference(node)) literal = node.expression;
    if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword ||
        (ts.isIdentifier(node.expression) && node.expression.text === "require"))) literal = node.arguments[0];
    if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression) &&
        ts.isMetaProperty(node.expression.expression) && node.expression.name.text === "glob" && node.arguments.length) {
      checkGlob(node.arguments[0], node.arguments[1]);
    }
    if (literal && ts.isStringLiteralLike(literal)) {
      for (const target of resolvePaths(file, literal.text, compilerOptions, aliases)) checkTarget(literal, target);
    }
    ts.forEachChild(node, visit);
  }
  visit(tree);
  return errors;
}

if (existsSync("tests")) {
  const { checkFixtures } = await import("../tests/framework/imports.mjs");
  checkFixtures(check);
}
for (const file of files) {
  if (!/\.[cm]?[jt]sx?$/.test(file)) continue;
  for (const error of check(file, readFileSync(file, "utf8"))) {
    console.error(error);
    process.exitCode = 1;
  }
}
