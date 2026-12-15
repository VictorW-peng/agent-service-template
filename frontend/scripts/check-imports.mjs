import path from "node:path";
import { existsSync, readFileSync } from "node:fs";
import ts from "typescript";

const root = process.cwd();
const config = ts.readConfigFile("tsconfig.json", ts.sys.readFile);
const { options } = ts.parseJsonConfigFileContent(config.config, ts.sys, root);
const relative = file => path.relative(root, file).split(path.sep).join("/");
const chat = "src/framework/chat";
const api = "src/framework/api";
const files = ["src", "tests"].flatMap(folder => ts.sys.readDirectory(folder).map(relative));

function allowed(file, target) {
  if (/^(?:\.\.\/)*(?:src\/|tests\/)?examples(?:\/|$)/.test(target)) return false;
  if (file.startsWith("tests/framework/")) return true;
  if (file.startsWith("tests/business/") && target.startsWith("tests/business/")) return true;
  if (file.startsWith("src/business/") || file.startsWith("tests/business/")) {
    return target.startsWith("src/business/") || [api, chat, "src/chat"].includes(target);
  }
  if (file === "src/main.tsx") return ["src/business/App", chat, "src/base.css"].includes(target);
  if (file === "src/chat/index.ts") return [api, chat].includes(target);
  if (!file.startsWith("src/framework/")) return false;
  if (target.startsWith(chat + "/")) {
    if (!file.startsWith(chat + "/")) return false;
    const part = target.split("/")[3];
    if (file.startsWith(chat + "/hooks/")) return ["hooks", "api", "types", "context"].includes(part);
    if (file.startsWith(chat + "/components/")) return ["components", "hooks", "types", "context"].includes(part);
    return true;
  }
  if (target.startsWith(api + "/")) return file.startsWith(api + "/");
  return target === api || /^src\/framework\/(hooks|components)\//.test(target);
}

function resolve(file, specifier, compilerOptions) {
  // A leading # can be part of a TypeScript or package import alias.
  const name = specifier.replace(/(?!^)[?#].*$/, "");
  const result = ts.resolveModuleName(name, path.resolve(file), compilerOptions, ts.sys).resolvedModule;
  if (result && !result.isExternalLibraryImport) return relative(result.resolvedFileName);
  if (name.startsWith(".")) return relative(path.resolve(path.dirname(file), name));
  if (name.startsWith("/")) return path.posix.normalize(name).slice(1);
  if (/^(src|tests|examples)\//.test(name)) return name;
}

function check(file, source, compilerOptions = options) {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest);
  const errors = [];
  function checkTarget(node, resolved) {
    const target = resolved?.replace(/\.[cm]?[jt]sx?$/, "").replace(/\/index$/, "");
    if (target && !allowed(file, target)) {
      const { line } = tree.getLineAndCharacterOfPosition(node.getStart(tree));
      errors.push(`${file}:${line + 1} -> ${target}`);
    }
  }
  function checkGlob(argument) {
    const patterns = ts.isArrayLiteralExpression(argument) ? argument.elements : [argument];
    const include = [], exclude = [];
    for (const pattern of patterns) {
      if (!ts.isStringLiteralLike(pattern)) continue;
      const negative = pattern.text.startsWith("!");
      const name = negative ? pattern.text.slice(1) : pattern.text;
      const glob = name.startsWith("/") ? path.posix.normalize(name).slice(1)
        : path.posix.join(path.posix.dirname(file), name);
      (negative ? exclude : include).push(glob);
    }
    for (const candidate of files) {
      const matches = glob => path.posix.matchesGlob(candidate, glob);
      if (include.some(matches) && !exclude.some(matches)) checkTarget(argument, candidate);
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
      checkGlob(node.arguments[0]);
    }
    if (literal && ts.isStringLiteralLike(literal)) checkTarget(literal, resolve(file, literal.text, compilerOptions));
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
