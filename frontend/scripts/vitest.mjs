// Runs Vitest from this project's directory with an upper-case Windows drive
// letter. A terminal that starts in "c:\..." (VS Code often does) otherwise
// makes Vitest load twice, once per drive-letter case, and every suite fails
// with "Vitest failed to find the current suite". No-op on Linux and macOS.
import { spawnSync } from "node:child_process";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const upperDrive = (p) => p.replace(/^[a-z]:/, (d) => d.toUpperCase());

const root = upperDrive(fileURLToPath(new URL("..", import.meta.url)));
const bin = join(root, "node_modules", "vitest", "vitest.mjs");

const result = spawnSync(process.execPath, [bin, ...process.argv.slice(2)], { cwd: root, stdio: "inherit" });
process.exit(result.status ?? 1);
