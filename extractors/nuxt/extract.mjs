import { createHash } from "node:crypto";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { parseConfig } from "./config.mjs";
import { scanPage } from "./scan-page.mjs";
import { createSourceLoader } from "./source.mjs";
import { tracePage } from "./trace-calls.mjs";

const { name, version } = JSON.parse(readFileSync(new URL("./package.json", import.meta.url), "utf8"));

function* pageFiles(directory, excludedPrefixes, parent = "") {
  const entries = readdirSync(directory, { withFileTypes: true });
  for (const entry of entries) {
    const file = parent + entry.name;
    if (entry.isDirectory() && !excludedPrefixes.some((prefix) => entry.name.startsWith(prefix))) {
      yield* pageFiles(join(directory, entry.name), excludedPrefixes, file + "/");
    } else if (entry.isFile() && entry.name.endsWith(".vue")) {
      yield file;
    }
  }
}

function recordEvidence(evidence, file, method, { line, column } = { line: 1, column: 0 }) {
  const id = `${file}:${line}:${column + 1}:${method}`;
  evidence.set(id, { id, file, line, method });
  return id;
}

function recordLocalOperation(operations, id, operation, evidenceId) {
  const existing = operations.get(id);
  if (existing) {
    if (operation.effect === "write") existing.effect = "write";
    if (!existing.evidence_ids.includes(evidenceId)) existing.evidence_ids.push(evidenceId);
    return;
  }

  const { method, route, effect } = operation;
  operations.set(id, {
    kind: "operation", id, title: `${method} ${route}`, summary: "",
    field_sources: { title: "extracted", summary: "extracted", keywords: "extracted",
      audiences: "extracted", effect: "declared" },
    keywords: [], audiences: [], method, route, effect, evidence_ids: [evidenceId],
  });
}

export function extractSnapshot(root, configBytes, commit) {
  if (!/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/u.test(commit)) {
    throw new Error("commit 必須是 40 或 64 位的小寫十六進位 Git SHA。");
  }
  const config = parseConfig(configBytes);
  const { service, repo, pagesDir, excludedPrefixes } = config;
  const directory = join(root, pagesDir);
  const loader = createSourceLoader(root, config);
  const entities = [];
  const relations = [];
  const coverageGaps = [];
  const evidence = new Map();
  const operations = new Map();

  for (const relativeFile of [...pageFiles(directory, excludedPrefixes)].sort()) {
    const stem = relativeFile.slice(0, -".vue".length);
    const file = pagesDir + "/" + relativeFile;
    const { feature, calls, gaps } = scanPage(file, stem, tracePage(file, loader, config), config);
    let reference;
    if (feature) {
      const id = `${service}:feature/${encodeURIComponent(stem)}`;
      const { location, ...metadata } = feature;
      const evidenceId = recordEvidence(evidence, file, "page-metadata", location);
      reference = { kind: "feature", id };
      entities.push({ ...reference, ...metadata, evidence_ids: [evidenceId] });
    }

    const uses = new Map();
    for (const { operation, file: callFile, location, method } of calls) {
      const evidenceId = recordEvidence(evidence, callFile, method, location);
      const id = `${operation.service}:${operation.method} ${operation.route}`;
      if (!uses.has(id)) {
        const target = { kind: "operation", id };
        if (operation.service !== service) target.service = operation.service;
        uses.set(id, { kind: "uses", source: reference, target, evidence_ids: [] });
      }
      uses.get(id).evidence_ids.push(evidenceId);
      if (operation.service === service) recordLocalOperation(operations, id, operation, evidenceId);
    }
    relations.push(...uses.values());

    for (const { kind, reason, file: gapFile, location, method, chain = [] } of gaps) {
      const evidenceId = recordEvidence(evidence, gapFile, method, location);
      const chainIds = chain.map((site) => recordEvidence(evidence, site.file, "call-chain", site.location));
      const gap = { kind, reason, evidence_ids: [evidenceId, ...new Set(chainIds)] };
      if (reference) gap.scope = reference;
      coverageGaps.push(gap);
    }
  }

  return {
    schema_version: 3,
    service, repo, commit,
    extractor: { name, version },
    config_digest: "sha256:" + createHash("sha256").update(configBytes).digest("hex"),
    entities: [...entities, ...operations.values()],
    relations,
    evidence: [...evidence.values()],
    coverage_gaps: coverageGaps,
  };
}
