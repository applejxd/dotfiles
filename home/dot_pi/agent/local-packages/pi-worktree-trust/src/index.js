// pi-worktree-trust の Pi 拡張エントリポイント。
// 単体バイナリ版 Pi では動的 import() が jiti alias を通らないため静的 namespace import を使い、export 欠損時は core 側で undecided へ落とす。
// see docs/spec/agent-config-generation.md#worktree-への-project-trust-継承
import * as piCodingAgent from "@earendil-works/pi-coding-agent";
import { registerWorktreeTrust } from "./core.js";

export default function worktreeTrust(pi) {
  registerWorktreeTrust(pi, piCodingAgent);
}
