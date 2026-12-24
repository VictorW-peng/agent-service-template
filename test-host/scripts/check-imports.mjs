import path from "node:path";
import { existsSync, readFileSync } from "node:fs";
import ts from "typescript";
import { resolveConfig } from "vite";

const root = process.cwd();
const config = ts.readConfigFile("tsconfig.json", ts.sys.readFile);
const { options } = ts.parseJsonConfigFileContent(config.config, ts.sys, root);
const vite = await resolveConfig({}, "build");
const relative = file => path.relative(root, file).split(path.sep).join("/");
const mod = "../frontend-module";
const files = [mod, "src", "tests"].flatMap(folder => ts.sys.readDirectory(folder).map(relative));
const examples = /(^|\/)examples(\/|$)/;
const forbiddenPackages = /^(antd|@ant-design|react-markdown)(\/|$)/;

function allowed(file, target, typeOnly) {
  if (examples.test(target)) return false;
  if (file.startsWith("tests/")) return true;
  if (file.startsWith("src/")) return target.startsWith("src/") || target === mod;
  const core = mod + "/core";
  const components = mod + "/components/";
  const renderers = mod + "/renderers";
  if (file.startsWith(core + "/")) {
    if (file === core + "/stream.ts") return target === core + "/types";
    return target.startsWith(core + "/") && !/\.(css|less|s[ac]ss|styl)$/.test(target);
  }
  if (file.startsWith(components)) return target.startsWith(components) || target === core;
  if (file.startsWith(renderers + "/")) {
    return target.startsWith(renderers + "/") || (target === core && typeOnly);
  }
  return file === mod + "/index.ts" && (target.startsWith(components) ||
    [core, renderers, mod + "/style.css"].includes(target));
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
    if (result && !result.isExternalLibraryImport && !relative(result.resolvedFileName).startsWith("node_modules/"))
      return [relative(result.resolvedFileName)];
  }
  if (name.startsWith("/")) return [path.posix.normalize(name.slice(1))];
  if (name.startsWith(".")) return [path.posix.join(globBase ?? path.posix.dirname(file), name)];
  // TypeScript resolves concrete module names, but not wildcard imports.
  for (const [key, paths] of Object.entries(compilerOptions.paths ?? {})) {
    const [prefix, suffix] = key.split("*");
    if (!glob && paths.every(p => p.startsWith("./node_modules/"))) continue;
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
  function checkTarget(node, resolved, typeOnly = false) {
    const target = resolved?.replace(/\.[cm]?[jt]sx?$/, "").replace(/\/index$/, "");
    if (target && !allowed(file, target, typeOnly)) {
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
          base = value.startsWith("/") ? path.posix.normalize(value.slice(1)) : path.posix.join(base, value);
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
    if (file.startsWith(mod + "/core/") && (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
        ts.isIdentifier(node.tagName) && /^[a-z]/.test(node.tagName.text)) {
      checkTarget(node, "<" + node.tagName.text + ">");
    }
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
      const targets = resolvePaths(file, literal.text, compilerOptions, aliases);
      const named = node.importClause?.namedBindings ?? node.exportClause;
      const typeOnly = node.importClause?.isTypeOnly || node.isTypeOnly || ts.isImportTypeNode(node) ||
        (!node.importClause?.name && named?.elements?.length && named.elements.every(item => item.isTypeOnly));
      for (const target of targets) checkTarget(literal, target, typeOnly);
      // Legacy UI and markdown wrappers are forbidden anywhere inside frontend-module.
      if (!targets.length && file.startsWith(mod + "/") && forbiddenPackages.test(literal.text))
        checkTarget(literal, literal.text);
      // The protocol core has no runtime dependencies outside React.
      else if (!targets.length && file.startsWith(mod + "/core/") && !["react", "react-dom"].includes(literal.text))
        checkTarget(literal, literal.text);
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
