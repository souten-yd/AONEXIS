import {createHash} from "node:crypto";
import {createRequire} from "node:module";
import {defineConfig, mergeConfig} from "vite";
import original from "../vite.config.ts";
const entry = createRequire(import.meta.url).resolve("@xterm/xterm");
export default defineConfig(async env => mergeConfig(
  await (typeof original === "function" ? original(env) : original),
  {
    resolve: {alias: [{find: /^@xterm\/xterm$/, replacement: entry}]},
    plugins: [{
      name: "mac-terminal-history-reset",
      enforce: "pre",
      transform(code, id) {
        if (!id.endsWith("/terminal/controllers/TerminalConnectionController.ts")) return;
        // 切断から30秒経ち、サーバーが履歴を作り直したときは、旧出力番号を継承しない。
        // 差分再開の resume_ready ではリセットしない。上流でファイルが変われば適用しない。
        if (createHash("sha256").update(code).digest("hex") !==
            "e3cdf8fc4e9079eb59ea16cb43e51a044ecffb0f7ba27a46fb52f34c73fa3787") return;
        console.info("Mac: reset terminal sequence on full history replay");
        return {code: code.replace("this.counters.historyReset += 1;",
          "this.lastSequence = 0; this.counters.historyReset += 1;"), map: null};
      },
    }],
  }
));
