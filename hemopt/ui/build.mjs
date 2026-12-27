// Bygger panelen till ../src/hemopt/static. Resultatet versionshanteras, så att
// tillägget kan byggas på en Raspberry Pi utan Node.
import { build } from 'esbuild';
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';

const out = '../src/hemopt/static';
rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });
await build({
  entryPoints: { app: 'src/main.tsx' },
  outdir: out,
  bundle: true,
  minify: true,
  format: 'esm',
  target: 'es2022',
  jsx: 'automatic',
  legalComments: 'linked',
  define: { 'process.env.NODE_ENV': '"production"' },
  loader: { '.ttf': 'empty', '.woff2': 'empty', '.svg': 'dataurl' },
});
cpSync('src/index.html', `${out}/index.html`);

// Grafanas ikoner hämtas som filer. Bara de som används följer med.
const icons = [
  'angle-down', 'angle-up', 'angle-right', 'bolt', 'check', 'check-circle', 'exclamation-circle',
  'exclamation-triangle', 'info-circle', 'times', 'cog', 'home-alt', 'fire', 'chart-line', 'minus', 'plus',
  'search', 'save', 'apps',
];
const from = 'node_modules/@grafana/ui/dist/public/img/icons/unicons';
mkdirSync(`${out}/img/icons/unicons`, { recursive: true });
for (const i of icons) cpSync(`${from}/${i}.svg`, `${out}/img/icons/unicons/${i}.svg`);

const version = JSON.parse(readFileSync('node_modules/@grafana/ui/package.json', 'utf8')).version;
cpSync('node_modules/@grafana/ui/LICENSE_APACHE2', `${out}/LICENSE-grafana.txt`);
writeFileSync(
  `${out}/THIRD_PARTY.txt`,
  `Panelen är byggd med Grafanas öppna gränssnittsbibliotek (@grafana/ui och @grafana/data ${version},
Apache License 2.0, https://github.com/grafana/grafana) och uPlot (MIT). Grafana är ett varumärke
som tillhör Grafana Labs. Det här projektet är inte knutet till Grafana Labs.
Licenstexten finns i LICENSE-grafana.txt och övriga licenser i app.js.LEGAL.txt.
`,
);
