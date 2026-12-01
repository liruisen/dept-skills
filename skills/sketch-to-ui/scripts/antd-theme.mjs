#!/usr/bin/env node
/**
 * antd-theme.mjs · 用组件库自己的算法算出项目完整的主题，产出 sketch.py diff-theme 用的 theme.json。
 *
 * 用法：
 *   node antd-theme.mjs <项目根> --config <主题配置文件> [--out theme.json]
 *   node antd-theme.mjs <项目根> --overrides '{"token":{"colorPrimary":"#1677ff"},"components":{}}' [--out theme.json]
 *
 * 支持 ant-design-vue 4.x 和 antd 5.x（同一套 token 算法）。
 *
 * 为什么要打包：库里的文件是给打包器用的，import 不带扩展名，Node 直接加载不了。所以先用项目里的 esbuild
 * 打成单文件再跑。Vite 项目一般都带着 esbuild；找不到就报错退出，这时改用手写的 theme.json。
 *
 * --config 直接吃主题配置文件（默认导出那个对象），token 覆盖和 components 覆盖都从文件里来，不用手抄。
 * <项目根> 指装有 node_modules/ant-design-vue 的那一层；前端在子目录里就指到子目录。
 */
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const args = process.argv.slice(2);
const read = (flag) => {
  const index = args.indexOf(flag);
  return index >= 0 ? args[index + 1] : null;
};
const fail = (message) => {
  console.error(message);
  process.exit(1);
};

if (!args[0] || args[0].startsWith("-")) fail("用法见文件开头的注释：antd-theme.mjs <项目根> --config <主题配置文件>");
const root = path.resolve(args[0]);
const configArg = read("--config"), overridesText = read("--overrides");
if (!configArg && !overridesText) fail("要给 --config <主题配置文件> 或 --overrides <JSON> 其中一个。");
// 配置文件的相对路径按项目根算，--out 的相对路径按当前目录算
const configPath = configArg ? path.resolve(root, configArg) : null;
const outPath = path.resolve(read("--out") || "theme.json");

function findLibrary(base) {
  for (const name of ["ant-design-vue", "antd"]) {
    const dir = path.join(base, "node_modules", name);
    if (fs.existsSync(path.join(dir, "es", "theme", "themes", "default", "index.js"))) {
      const version = JSON.parse(fs.readFileSync(path.join(dir, "package.json"), "utf8")).version;
      return { name, version, dir: path.join(dir, "es", "theme") };
    }
  }
  return null;
}

function findEsbuild(base) {
  const direct = path.join(base, "node_modules", ".bin", "esbuild");
  if (fs.existsSync(direct)) return direct;
  const nested = path.join(base, "node_modules", "esbuild", "bin", "esbuild");
  if (fs.existsSync(nested)) return nested;
  const store = path.join(base, "node_modules", ".pnpm");
  if (!fs.existsSync(store)) return null;
  // pnpm 把 esbuild 放在 node_modules/.pnpm/esbuild@x.y.z_zzz/node_modules/esbuild/bin/esbuild，可能有好几个版本，取最高的
  const hits = fs.readdirSync(store).filter((name) => name.startsWith("esbuild@"))
    .map((name) => ({ file: path.join(store, name, "node_modules", "esbuild", "bin", "esbuild"), key: name.slice(8).split("_")[0] }))
    .filter((hit) => fs.existsSync(hit.file));
  hits.sort((a, b) => b.key.localeCompare(a.key, "en", { numeric: true }));
  return hits.length ? hits[0].file : null;
}

const lib = findLibrary(root);
if (!lib) fail(root + " 下没找到 node_modules/ant-design-vue 或 node_modules/antd。前端在子目录里就把 <项目根> 指到子目录。");
const esbuild = findEsbuild(root);
if (!esbuild) fail(root + " 下没找到 esbuild。装一个，或者手写 theme.json（格式见 assets/theme.example.json）。");

const source = [
  'import derivative from ' + JSON.stringify(path.join(lib.dir, "themes", "default", "index.js")) + ";",
  'import seedToken from ' + JSON.stringify(path.join(lib.dir, "themes", "seed.js")) + ";",
  'import formatToken from ' + JSON.stringify(path.join(lib.dir, "util", "alias.js")) + ";",
  configPath ? 'import config from ' + JSON.stringify(configPath) + ";" : "const config = null;",
  "const input = config || " + (overridesText || "{}") + ";",
  "const overrides = input.token || {};",
  // 和库内部 useToken 的顺序一致：种子 + token 覆盖 → 推导 → 别名 → 再把非种子 key 的覆盖叠回去
  "const derived = derivative({ ...seedToken, ...overrides });",
  "const token = formatToken({ ...(Array.isArray(derived) ? Object.assign({}, ...derived) : derived), override: overrides });",
  'export default { token, components: input.components || {} };',
].join("\n");

const work = fs.mkdtempSync(path.join(os.tmpdir(), "sketch-to-ui-antd-"));
const entry = path.join(work, "entry.mjs"), bundle = path.join(work, "bundle.mjs");
fs.writeFileSync(entry, source);
const built = spawnSync(esbuild, [entry, "--bundle", "--platform=node", "--format=esm", "--target=node18", "--outfile=" + bundle, "--log-level=error"], { encoding: "utf8" });
if (built.status !== 0) {
  fs.rmSync(work, { recursive: true, force: true });
  fail("esbuild 打包失败：\n" + (built.stderr || built.stdout || built.error || ""));
}
let result;
try {
  result = (await import(pathToFileURL(bundle).href)).default;
} catch (error) {
  fail("运行主题算法出错：" + error.message);
}
fs.rmSync(work, { recursive: true, force: true });

const group = (prefix, type) => Object.fromEntries(Object.entries(result.token).filter(([key, value]) => key.startsWith(prefix) && typeof value === type));
const theme = {
  project: path.basename(root),
  sources: [
    configPath ? path.relative(root, configPath) : "--overrides",
    lib.name + "@" + lib.version + " 的 token 算法（种子 → 推导 → 别名 → 覆盖）",
  ],
  colors: group("color", "string"),
  fontSizes: group("fontSize", "number"),
  lineHeights: group("lineHeight", "number"),
  radii: group("borderRadius", "number"),
  lineWidths: group("lineWidth", "number"),
  controlHeights: group("controlHeight", "number"),
  fontFamily: result.token.fontFamily,
  componentOverrides: result.components,
};
// --out 指到的目录可能还不存在（比如第 1 步没跑过，out/ 还没建出来）
fs.mkdirSync(path.dirname(outPath), { recursive: true });
fs.writeFileSync(outPath, JSON.stringify(theme, null, 1) + "\n");
console.log([
  lib.name + "@" + lib.version + " → 共 " + Object.keys(result.token).length + " 个 token",
  "颜色 " + Object.keys(theme.colors).length + " 个，字号 " + Object.keys(theme.fontSizes).length + " 个，圆角 " + Object.keys(theme.radii).length + " 个，线宽 " + Object.keys(theme.lineWidths).length + " 个",
  "控件高度：" + Object.entries(theme.controlHeights).map(([key, value]) => key + " " + value).join("，"),
  "组件级覆盖：" + (Object.keys(theme.componentOverrides).length ? Object.keys(theme.componentOverrides).join("、") : "无"),
  "theme.json → " + outPath,
].join("\n"));
