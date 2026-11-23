// Build-time check of the vendored themes (pi stage of the Dockerfile): load each with the Pi just installed, its own
// loader and schema, and keep only those it accepts, so Pi never reports an invalid theme at start. Fails if the
// loader cannot be imported (Pi moved it: update this path) or if the default theme is not among the kept ones.
// usage: node check-themes.mjs SRC_DIR DEST_DIR DEFAULT_THEME
import fs from "node:fs";
import path from "node:path";

const [src, dest, def] = process.argv.slice(2);
const D = "/opt/openjail/pi/node_modules/@earendil-works/pi-coding-agent/dist/modes/interactive/theme";
const theme = await import(`${D}/theme.js`);
const schema = await import(`${D}/theme-schema.js`);
theme.setThemeJsonValidator(schema.validateThemeJson);
fs.mkdirSync(dest, { recursive: true });
const kept = [];
for (const f of fs.readdirSync(src).filter((f) => f.endsWith(".json")).sort()) {
	try {
		const t = theme.loadThemeFromPath(path.join(src, f), "truecolor");
		if (`${t.name}.json` !== f) throw new Error(`its name is "${t.name}"`);
		fs.copyFileSync(path.join(src, f), path.join(dest, f));
		kept.push(t.name);
	} catch (e) {
		console.log(`themes: skipping ${f}: ${String(e.message).split("\n")[0]}`);
	}
}
if (!kept.includes(def)) {
	console.error(`themes: the default theme ${def} is not among the valid ones`);
	process.exit(1);
}
console.log(`themes: ${kept.length} kept`);
