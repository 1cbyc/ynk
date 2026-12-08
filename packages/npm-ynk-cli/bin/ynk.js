#!/usr/bin/env node
// ynk-cli npm launcher | Built by github.com/1cbyc

"use strict";

const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const pkg = require("../package.json");

const VERSION = pkg.version;
const IS_WIN = process.platform === "win32";
const SELF_PATH = safeRealpath(__filename);

function safeRealpath(filePath) {
  try {
    return fs.realpathSync(filePath);
  } catch {
    return path.resolve(filePath);
  }
}

function getCacheDir() {
  if (IS_WIN) {
    const localAppData = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
    return path.join(localAppData, "ynk-cli");
  }
  const xdg = process.env.XDG_CACHE_HOME || path.join(os.homedir(), ".cache");
  return path.join(xdg, "ynk-cli");
}

function getVenvBin(venvDir, name) {
  return IS_WIN
    ? path.join(venvDir, "Scripts", `${name}.exe`)
    : path.join(venvDir, "bin", name);
}

function commandWorks(cmd, args) {
  const res = spawnSync(cmd, args, { stdio: "ignore" });
  return res.status === 0;
}

function findExternalYnkBinary() {
  if (process.env.YNK_PYTHON_BIN && fs.existsSync(process.env.YNK_PYTHON_BIN)) {
    return process.env.YNK_PYTHON_BIN;
  }

  const rawPath = process.env.PATH || "";
  const dirs = rawPath.split(path.delimiter).filter(Boolean);
  const candidates = IS_WIN ? ["ynk.exe", "ynk.cmd", "ynk.bat"] : ["ynk"];

  for (const dir of dirs) {
    for (const name of candidates) {
      const full = path.join(dir, name);
      if (!fs.existsSync(full)) continue;
      const real = safeRealpath(full);
      if (real === SELF_PATH || real.includes(`${path.sep}node_modules${path.sep}`)) {
        continue;
      }
      return full;
    }
  }
  return null;
}

function findPython() {
  const probes = IS_WIN
    ? [
        { cmd: "py", prefix: ["-3"] },
        { cmd: "python", prefix: [] },
        { cmd: "python3", prefix: [] },
      ]
    : [
        { cmd: "python3", prefix: [] },
        { cmd: "python", prefix: [] },
      ];

  for (const probe of probes) {
    const res = spawnSync(
      probe.cmd,
      [
        ...probe.prefix,
        "-c",
        "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)",
      ],
      { stdio: "ignore" }
    );
    if (res.status === 0) return probe;
  }
  return null;
}

function ensureManagedVenv() {
  const cacheDir = getCacheDir();
  const venvDir = path.join(cacheDir, "venv");
  const ynkBin = getVenvBin(venvDir, "ynk");
  const markerFile = path.join(venvDir, ".ynk-version");

  if (fs.existsSync(ynkBin) && fs.existsSync(markerFile)) {
    const installed = fs.readFileSync(markerFile, "utf8").trim();
    if (installed === VERSION) {
      return ynkBin;
    }
  }

  const py = findPython();
  if (!py) {
    console.error("ynk-cli requires Python 3.10 or newer.");
    console.error("Install Python from https://www.python.org/downloads/ or see https://ynk.nsisong.com/cli/");
    process.exit(1);
  }

  fs.mkdirSync(cacheDir, { recursive: true });
  if (!fs.existsSync(ynkBin)) {
    console.error(`[ynk-cli] Setting up isolated Python environment for ynk ${VERSION}...`);
    const mk = spawnSync(py.cmd, [...py.prefix, "-m", "venv", venvDir], { stdio: "inherit" });
    if (mk.status !== 0) {
      process.exit(mk.status || 1);
    }
  }

  const pipBin = getVenvBin(venvDir, "pip");
  const install = spawnSync(pipBin, ["install", "--quiet", `ynk==${VERSION}`], {
    stdio: "inherit",
  });
  if (install.status !== 0) {
    console.error(`[ynk-cli] Failed to install ynk==${VERSION} from PyPI.`);
    process.exit(install.status || 1);
  }

  fs.writeFileSync(markerFile, `${VERSION}\n`, "utf8");
  return ynkBin;
}

function run(cmd, args) {
  const res = spawnSync(cmd, args, { stdio: "inherit" });
  if (res.error) {
    console.error(`[ynk-cli] Failed to run ${cmd}: ${res.error.message}`);
    process.exit(1);
  }
  process.exit(res.status ?? 0);
}

function main() {
  const args = process.argv.slice(2);

  const external = findExternalYnkBinary();
  if (external) {
    run(external, args);
    return;
  }

  if (commandWorks("uvx", ["--version"])) {
    run("uvx", ["--from", `ynk==${VERSION}`, "ynk", ...args]);
    return;
  }

  const managed = ensureManagedVenv();
  run(managed, args);
}

main();
