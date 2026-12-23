import { useEffect, useRef, useState } from "react";
import { toWav } from "../../lib/wav";

const MAX_SECONDS = 25;
const MAX_ENCODED = 5 * 1024 * 1024;

async function pcmFile(blob: Blob): Promise<File> {
  if (!blob.size || blob.size > MAX_ENCODED) throw new Error("1〜25 秒の音声を録音してください。");
  return new File([await toWav(blob, MAX_SECONDS, 1)], "マイク録音.wav", { type: "audio/wav" });
}

export function ReferenceRecorder({ onFile, disabled }: { onFile: (file?: File) => void; disabled: boolean }) {
  const [state, setState] = useState<"idle" | "requesting" | "recording" | "preparing">("idle");
  const [message, setMessage] = useState("");
  const [url, setUrl] = useState("");
  const active = useRef<{ recorder: MediaRecorder; stream: MediaStream; timer: number }>();
  const generation = useRef(0);
  const supported = window.isSecureContext && !!navigator.mediaDevices?.getUserMedia && typeof MediaRecorder !== "undefined";
  useEffect(() => {
    const release = () => {
      generation.current++;
      if (active.current) {
        const { recorder, stream, timer } = active.current;
        active.current = undefined;
        window.clearTimeout(timer);
        if (recorder.state !== "inactive") recorder.stop();
        stream.getTracks().forEach((track) => track.stop());
      }
    };
    const hide = () => { release(); setState("idle"); };
    const visibility = () => { if (document.visibilityState === "hidden") hide(); };
    window.addEventListener("pagehide", hide);
    document.addEventListener("visibilitychange", visibility);
    return () => {
      window.removeEventListener("pagehide", hide);
      document.removeEventListener("visibilitychange", visibility);
      release();
    };
  }, []);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);

  async function start() {
    const g = ++generation.current;
    let stream: MediaStream | undefined;
    setMessage(""); setUrl(""); onFile(undefined); setState("requesting");
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: { ideal: 1 } } });
      if (g !== generation.current || document.visibilityState === "hidden") { stream.getTracks().forEach((track) => track.stop()); return; }
      const source = stream;
      const mimeType = ["audio/mp4", "audio/webm;codecs=opus", "audio/webm"]
        .find((mime) => MediaRecorder.isTypeSupported?.(mime));
      const recorder = new MediaRecorder(source, mimeType ? { mimeType } : undefined);
      const chunks: Blob[] = [];
      let size = 0;
      let failed = false;
      const stop = () => { if (recorder.state !== "inactive") recorder.stop(); };
      recorder.ondataavailable = ({ data }) => {
        size += data.size;
        if (size > MAX_ENCODED) { failed = true; stop(); }
        else if (data.size) chunks.push(data);
      };
      recorder.onerror = () => { failed = true; stop(); };
      recorder.onstop = async () => {
        if (active.current?.recorder === recorder) {
          window.clearTimeout(active.current.timer);
          active.current = undefined;
        }
        source.getTracks().forEach((track) => track.stop());
        if (g !== generation.current) return;
        setState("preparing");
        try {
          if (failed) throw new Error("録音に失敗しました。もう一度録るか、WAV を選んでください。");
          const file = await pcmFile(new Blob(chunks, { type: recorder.mimeType }));
          if (g === generation.current) { setUrl(URL.createObjectURL(file)); onFile(file); }
        } catch (e) {
          if (g === generation.current) setMessage(e instanceof Error ? e.message : "録音の変換に失敗しました。");
        } finally {
          if (g === generation.current) setState("idle");
        }
      };
      recorder.start(1000);
      active.current = { recorder, stream: source, timer: window.setTimeout(stop, MAX_SECONDS * 1000) };
      setState("recording");
    } catch {
      stream?.getTracks().forEach((track) => track.stop());
      if (g === generation.current) {
        setState("idle"); setMessage("マイクを使えませんでした。ブラウザーのマイク許可を確認するか、WAV を選んでください。");
      }
    }
  }

  if (!supported) return <p role="status">マイク録音には HTTPS（または localhost）と対応ブラウザーが必要です。今の接続では WAV ファイルを選べます。</p>;
  return <div className="space-y-2">
    <p>1〜25 秒の声を録り、試聴後に保存します。保存を押すまでは端末から送信しません。</p>
    {state === "recording"
      ? <button type="button" className="min-h-10 underline" onClick={() => active.current?.recorder.stop()}>録音を停止</button>
      : <button type="button" className="min-h-10 underline" onClick={() => void start()} disabled={disabled || state !== "idle"}>
        {state === "requesting" ? "マイクの許可を確認中…" : state === "preparing" ? "録音を準備中…" : url ? "録り直す" : "マイクで録音"}
      </button>}
    {message && <p role="alert">{message}</p>}
    {url && <audio className="w-full" controls src={url} aria-label="録音した見本音声" />}
  </div>;
}
