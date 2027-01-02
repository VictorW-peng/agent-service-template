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
const manifestPath = mod + "/dependencies.json";
const packageJsonPath = "package.json";
const files = [mod, "src", "tests"].flatMap(folder => ts.sys.readDirectory(folder).map(relative));
const examples = /(^|\/)examples(\/|$)/;
const forbiddenPackages = /^(antd|@ant-design|react-markdown)(\/|$)/;
const packagePattern = /^(?:@[a-z0-9-~][a-z0-9-._~]*\/)?[a-z0-9-~][a-z0-9-._~]*$/;
const hostPackages = new Set(["react", "react-dom"]);
const hostTypePackages = new Set(["@types/react", "@types/react-dom"]);

function isPlainObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function readJson(filePath) {
  try {
    return { data: JSON.parse(readFileSync(filePath, "utf8")), error: null };
  } catch (error) {
    return { data: null, error: `${filePath}: ${error.message}` };
  }
}

function barePackageName(specifier) {
  const clean = specifier.replace(/(?!^)[?#].*$/, "");
  if (!clean || clean.startsWith(".") || clean.startsWith("/") || clean.startsWith("#")) return null;
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(clean)) return null;
  if (clean.startsWith("@")) {
    const parts = clean.split("/");
    if (parts.length < 2 || parts[0].length < 2 || !parts[1]) return null;
    return `${parts[0]}/${parts[1]}`;
  }
  const first = clean.split("/")[0];
  return first || null;
}

function validateDependencyList(label, list, errors) {
  if (!Array.isArray(list)) {
    errors.push(`${label}: expected an array of sorted unique package names`);
    return null;
  }
  const seen = new Set();
  let previous = null;
  for (const item of list) {
    if (typeof item !== "string" || !packagePattern.test(item)) {
      errors.push(`${label}: invalid package name ${JSON.stringify(item)}`);
      continue;
    }
    if (seen.has(item)) {
      errors.push(`${label}: duplicate package "${item}"`);
    }
    if (previous !== null && previous > item) {
      errors.push(`${label}: must be sorted ("${item}" appears after "${previous}")`);
    }
    if (hostPackages.has(item) || hostTypePackages.has(item)) {
      errors.push(`${label}: must not include host-provided package "${item}"`);
    }
    if (forbiddenPackages.test(item)) {
      errors.push(`${label}: must not include forbidden package "${item}"`);
    }
    seen.add(item);
    previous = item;
  }
  return seen;
}

function checkDependenciesManifest(manifest, testHostPkg, runtimePackages) {
  const errors = [];
  if (!isPlainObject(manifest)) {
    errors.push(`${manifestPath}: expected a JSON object with "dependencies" and "devDependencies"`);
    return errors;
  }
  for (const key of Object.keys(manifest)) {
    if (key !== "dependencies" && key !== "devDependencies") {
      errors.push(`${manifestPath}: unexpected top-level key "${key}"`);
    }
  }
  const declaredDeps = validateDependencyList(`${manifestPath}#dependencies`, manifest.dependencies, errors);
  const declaredDevDeps = validateDependencyList(`${manifestPath}#devDependencies`, manifest.devDependencies, errors);
  if (declaredDeps && declaredDevDeps) {
    for (const pkg of declaredDeps) {
      if (declaredDevDeps.has(pkg)) {
        errors.push(`${manifestPath}: package "${pkg}" appears in both dependencies and devDependencies`);
      }
    }
  }
  if (declaredDeps && runtimePackages) {
    const usedNonHost = new Set([...runtimePackages].filter(pkg => !hostPackages.has(pkg)));
    for (const pkg of [...usedNonHost].sort()) {
      if (!declaredDeps.has(pkg)) {
        errors.push(`${manifestPath}: missing runtime dependency "${pkg}" imported by ${mod}`);
      }
    }
    for (const pkg of [...declaredDeps].sort()) {
      if (!usedNonHost.has(pkg)) {
        errors.push(`${manifestPath}: unused dependency "${pkg}" not imported at runtime by ${mod}`);
      }
    }
  }
  if (!isPlainObject(testHostPkg)) {
    errors.push(`${packageJsonPath}: expected a JSON object`);
    return errors;
  }
  const hostDeps = testHostPkg.dependencies;
  const hostDevDeps = testHostPkg.devDependencies;
  if (!isPlainObject(hostDeps)) {
    errors.push(`${packageJsonPath}: expected "dependencies" object`);
  } else if (declaredDeps) {
    const expectedHostDeps = new Set([...declaredDeps, ...hostPackages]);
    const actualHostDeps = new Set(Object.keys(hostDeps));
    for (const pkg of [...expectedHostDeps].sort()) {
      if (!actualHostDeps.has(pkg)) {
        errors.push(`${packageJsonPath}: missing dependency "${pkg}" required by ${manifestPath}`);
      }
    }
    for (const pkg of [...actualHostDeps].sort()) {
      if (!expectedHostDeps.has(pkg)) {
        errors.push(`${packageJsonPath}: unexpected dependency "${pkg}" not declared in ${manifestPath}`);
      }
    }
  }
  if (!isPlainObject(hostDevDeps)) {
    errors.push(`${packageJsonPath}: expected "devDependencies" object`);
  } else if (declaredDevDeps) {
    for (const pkg of [...declaredDevDeps].sort()) {
      if (!Object.hasOwn(hostDevDeps, pkg)) {
        errors.push(`${packageJsonPath}: missing devDependency "${pkg}" required by ${manifestPath}`);
      }
    }
  }
  return errors;
}

const manifestResult = readJson(manifestPath);
const packageJsonResult = readJson(packageJsonPath);
const manifestDependencies = new Set(
  Array.isArray(manifestResult.data?.dependencies)
    ? manifestResult.data.dependencies.filter(item => typeof item === "string")
    : [],
);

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

function check(
  file,
  source,
  compilerOptions = options,
  aliases = vite.resolve.alias,
  { declaredDependencies = manifestDependencies, runtimePackages = null } = {},
) {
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
    if (ts.isImportTypeNode(node)) literal = node.argument?.literal;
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
      const typeOnly = Boolean(
        node.importClause?.isTypeOnly || node.isTypeOnly || ts.isImportTypeNode(node) ||
        (!node.importClause?.name && named?.elements?.length && named.elements.every(item => item.isTypeOnly)),
      );
      for (const target of targets) checkTarget(literal, target, typeOnly);
      if (!targets.length && file.startsWith(mod + "/")) {
        const pkg = barePackageName(literal.text);
        // Legacy UI and markdown wrappers are forbidden anywhere inside frontend-module.
        if (forbiddenPackages.test(literal.text)) {
          checkTarget(literal, literal.text);
        // The protocol core has no runtime dependencies outside React.
        } else if (file.startsWith(mod + "/core/") && !hostPackages.has(literal.text)) {
          checkTarget(literal, literal.text);
        } else if (!typeOnly) {
          if (pkg) runtimePackages?.add(pkg);
          if (!pkg || (!hostPackages.has(pkg) && !declaredDependencies.has(pkg))) {
            checkTarget(literal, literal.text || "<empty>");
          }
        }
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(tree);
  return errors;
}

function checkCss(file, source, declaredDependencies = manifestDependencies, runtimePackages = null) {
  const errors = [];
  const stripped = source.replace(/\/\*[\s\S]*?\*\//g, match => match.replace(/[^\n]/g, " "));
  const importRe = /(?:^|(?<=[;\n}]))[ \t]*@import\s+(?:url\(\s*)?(?:"([^"]+)"|'([^']+)'|([^)\s;]+))\s*\)?/g;
  for (const match of stripped.matchAll(importRe)) {
    const specifier = match[1] ?? match[2] ?? match[3] ?? "";
    if (!specifier || specifier.startsWith(".") || specifier.startsWith("/") || /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(specifier)) {
      continue;
    }
    const line = stripped.slice(0, match.index).split("\n").length;
    if (forbiddenPackages.test(specifier)) {
      errors.push(`${file}:${line} -> ${specifier}`);
      continue;
    }
    const pkg = barePackageName(specifier);
    if (pkg) runtimePackages?.add(pkg);
    if (!pkg || (!hostPackages.has(pkg) && !declaredDependencies.has(pkg))) {
      errors.push(`${file}:${line} -> ${specifier}`);
    }
  }
  return errors;
}

if (existsSync("tests")) {
  const { checkFixtures } = await import("../tests/framework/imports.mjs");
  checkFixtures(check, { barePackageName, checkCss, checkDependenciesManifest });
}
const runtimePackages = new Set();
for (const file of files) {
  if (/\.[cm]?[jt]sx?$/.test(file)) {
    const fileErrors = check(file, readFileSync(file, "utf8"), options, vite.resolve.alias, {
      declaredDependencies: manifestDependencies,
      runtimePackages: file.startsWith(mod + "/") ? runtimePackages : null,
    });
    for (const error of fileErrors) {
      console.error(error);
      process.exitCode = 1;
    }
  } else if (file.startsWith(mod + "/") && file.endsWith(".css")) {
    for (const error of checkCss(file, readFileSync(file, "utf8"), manifestDependencies, runtimePackages)) {
      console.error(error);
      process.exitCode = 1;
    }
  }
}
if (manifestResult.error) {
  console.error(manifestResult.error);
  process.exitCode = 1;
}
if (packageJsonResult.error) {
  console.error(packageJsonResult.error);
  process.exitCode = 1;
}
if (!manifestResult.error && !packageJsonResult.error) {
  for (const error of checkDependenciesManifest(manifestResult.data, packageJsonResult.data, runtimePackages)) {
    console.error(error);
    process.exitCode = 1;
  }
}
