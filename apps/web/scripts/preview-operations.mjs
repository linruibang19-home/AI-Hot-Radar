import { execFileSync } from "node:child_process";
import { mkdir, mkdtemp, readFile, realpath, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const require = createRequire(import.meta.url);
const root = fileURLToPath(new URL("../", import.meta.url));
const sourceRoot = join(root, "src");
const out = join(root, "out");
const destination = process.argv[2] ? resolve(process.argv[2]) : join(out, "operations-preview");
await mkdir(out, { recursive: true });
const scratchRoot = await realpath(out);
const scratch = await mkdtemp(join(scratchRoot, "operations-build-"));

const openSourceFromLink = `<script>
  function openSourceFromLink() {
    const row = document.getElementById(location.hash.slice(1));
    if (!(row instanceof HTMLDetailsElement)) return;
    if (row.dataset.group !== 'attention') {
      document.getElementById('ops-filter-all').checked = true;
    }
    row.open = true;
    row.scrollIntoView({ block: 'nearest' });
  }
  addEventListener('hashchange', openSourceFromLink);
  openSourceFromLink();
</script>`;

try {
  execFileSync(process.execPath, [
    require.resolve("typescript/lib/tsc.js"),
    "--target", "ES2022", "--module", "commonjs", "--jsx", "react-jsx",
    "--esModuleInterop", "--resolveJsonModule", "--strict", "--skipLibCheck",
    "--rootDir", sourceRoot, "--outDir", scratch,
    join(sourceRoot, "features", "operations", "Workbench.tsx"),
  ], { stdio: "inherit" });
  const { Workbench, pages } = require(join(scratch, "features", "operations", "Workbench.js"));
  const css = await readFile(join(sourceRoot, "features", "operations", "workbench.css"), "utf8");
  await mkdir(destination, { recursive: true });
  for (const [page, title] of Object.entries(pages)) {
    const body = renderToStaticMarkup(createElement(Workbench, { page }));
    await writeFile(join(destination, `${page}.html`), `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="robots" content="noindex,nofollow">
  <title>${title} · AI HOT RADAR</title>
  <style>body{margin:0}\n${css}</style>
</head>
<body>
${body}
${page === "sources" ? openSourceFromLink : ""}
</body>
</html>
`, "utf8");
  }
  console.log(join(destination, "index.html"));
} finally {
  const resolvedScratch = await realpath(scratch);
  if (dirname(resolvedScratch) === scratchRoot && resolvedScratch === scratch) {
    await rm(resolvedScratch, { recursive: true, force: true });
  }
}
