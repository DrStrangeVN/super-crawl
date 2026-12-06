#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");
const SKILL_ROOT = path.join(ROOT, "skills/super-crawl");
const CATALOG_PATH = path.join(SKILL_ROOT, "companions/recommender/catalog.json");

function normalize(str) {
  return String(str || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/g, "d").replace(/[^a-z0-9:\s/.-]+/g, " ").replace(/\s+/g, " ").trim();
}

export function recommend(catalog, opts = {}) {
  const qNorm = normalize(opts.query);
  const ranked = catalog.archetypes.map((arch) => {
    let score = 0;
    const matched = [];
    for (const kw of arch.keywords || []) {
      const kwN = normalize(kw);
      const esc = kwN.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      if (new RegExp(`(?:^|\\s)${esc}(?:$|\\s)`).test(qNorm)) { score += kwN.includes(" ") ? 7 : 4; matched.push(kw); }
      else if (kwN.length >= 4 && qNorm.includes(kwN)) { score += 2; matched.push(kw); }
    }
    return { arch, score, matched };
  }).sort((a, b) => b.score - a.score);
  const chosen = ranked[0].score > 0 ? ranked[0] : { arch: catalog.archetypes[0], score: 0, matched: [] };
  const pb = catalog.playbooks[chosen.arch.primaryPlaybook];
  return {
    query: opts.query,
    archetype: { id: chosen.arch.id, title: chosen.arch.title, score: chosen.score, matched: chosen.matched },
    primaryPlaybook: { id: chosen.arch.primaryPlaybook, ...pb },
    readFirst: [...new Set([pb.file, ...(chosen.arch.templateRefs || [])])],
    engineRefs: chosen.arch.engineRefs,
  };
}

function runSelfTest(catalog) {
  const errs = [];
  for (const [id, p] of Object.entries(catalog.playbooks)) if (!fs.existsSync(path.join(SKILL_ROOT, p.file))) errs.push(`Missing playbook ${id}: ${p.file}`);
  for (const a of catalog.archetypes) for (const r of [...(a.templateRefs || []), ...(a.engineRefs || [])]) if (!fs.existsSync(path.join(SKILL_ROOT, r))) errs.push(`Missing ref in ${a.id}: ${r}`);
  const probes = [
    { query: "nâng cấp app rà soát đối thủ tìm tính năng mới", expect: "competitor-feature-discovery" },
    { query: "cào comment tiktok đối thủ", expect: "social-comments-mining" },
    { query: "lấy toàn bộ x thread và note tweet trên x.com", expect: "x-thread-reconstruction" },
    { query: "crawl docs sitemap llms.txt và extract json-ld", expect: "web-crawl-llms-extract" },
    { query: "chạy watchlist và osint username", expect: "watchlist-osint-fts" },
  ];
  for (const p of probes) {
    const out = recommend(catalog, p);
    if (out.archetype.id !== p.expect) errs.push(`Probe "${p.query}" expected ${p.expect}, got ${out.archetype.id}`);
  }
  if (errs.length) { console.error(errs.join("\n")); process.exit(1); }
  console.log(`Recommender self-test passed: ${Object.keys(catalog.playbooks).length} playbooks, ${catalog.archetypes.length} archetypes, ${probes.length} probes verified.`);
}

const isEntry = process.argv[1] && path.resolve(process.argv[1]) === path.resolve(new URL(import.meta.url).pathname);
if (isEntry) {
  const args = process.argv.slice(2);
  const catalog = JSON.parse(fs.readFileSync(CATALOG_PATH, "utf8"));
  if (args.includes("--help") || args.includes("-h")) { console.log("Usage: super-crawl-recommend [--query \"...\"] [--json] [--list] [--self-test]"); process.exit(0); }
  if (args.includes("--self-test")) runSelfTest(catalog);
  else if (args.includes("--list")) {
    for (const a of catalog.archetypes) console.log(`  - ${a.id.padEnd(30)} -> ${a.primaryPlaybook}`);
  } else {
    const qIdx = args.findIndex((x) => x === "--query" || x === "-q");
    const q = qIdx >= 0 ? (args[qIdx + 1] || "") : (args.find((x) => !x.startsWith("-")) || "");
    const res = recommend(catalog, { query: q });
    if (args.includes("--json")) console.log(JSON.stringify(res, null, 2));
    else {
      console.log(`=== super-crawl Recommendation ===\nArchetype: ${res.archetype.title} (${res.archetype.id})\nPlaybook:  ${res.primaryPlaybook.file}`);
      for (const f of [...res.readFirst, ...res.engineRefs]) console.log(`  - ${f}`);
    }
  }
}
