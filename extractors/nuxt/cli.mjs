import { readFileSync } from "node:fs";
import { parseArgs } from "node:util";
import { extractSnapshot } from "./extract.mjs";

const usage = "node extractors/nuxt/cli.mjs --root <Nuxt repo> --config <JSON 設定檔> --commit <Git SHA>";

try {
  const { values } = parseArgs({
    options: {
      root: { type: "string" },
      config: { type: "string" },
      commit: { type: "string" },
      help: { type: "boolean", short: "h" },
    },
  });
  if (values.help) {
    console.log(usage);
  } else {
    if (!values.root || !values.config || !values.commit) throw new Error(usage);
    const snapshot = extractSnapshot(values.root, readFileSync(values.config), values.commit);
    console.log(JSON.stringify(snapshot, null, 2));
  }
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
