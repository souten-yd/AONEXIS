/** ブラウザの録音（WebM・MP4 など）を、16 bit・1 ch の WAV に変える。 */
export async function toWav(blob: Blob, maxSeconds: number, minSeconds = 0): Promise<Blob> {
  const webkit = window as Window & { webkitAudioContext?: typeof AudioContext };
  const Context = window.AudioContext ?? webkit.webkitAudioContext;
  if (!Context) throw new Error("このブラウザーでは録音を WAV に変換できません。");
  const context = new Context();
  try {
    const audio = await context.decodeAudioData(await blob.arrayBuffer());
    const samples = Math.min(audio.length, Math.floor(audio.sampleRate * maxSeconds));
    if (samples < audio.sampleRate * minSeconds || audio.sampleRate < 8000 || audio.sampleRate > 96000) {
      throw new Error(minSeconds ? `${minSeconds} 秒以上録音してください。` : "録音を変換できませんでした。");
    }
    const bytes = new ArrayBuffer(44 + samples * 2);
    const view = new DataView(bytes);
    const write = (at: number, s: string) => [...s].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
    write(0, "RIFF"); view.setUint32(4, bytes.byteLength - 8, true); write(8, "WAVE");
    write(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
    view.setUint32(24, audio.sampleRate, true); view.setUint32(28, audio.sampleRate * 2, true);
    view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    write(36, "data"); view.setUint32(40, samples * 2, true);
    const channels = Array.from({ length: audio.numberOfChannels }, (_, i) => audio.getChannelData(i));
    for (let i = 0; i < samples; i++) {
      const value = Math.max(-1, Math.min(1, channels.reduce((n, channel) => n + channel[i], 0) / channels.length));
      view.setInt16(44 + i * 2, value * (value < 0 ? 32768 : 32767), true);
    }
    return new Blob([bytes], { type: "audio/wav" });
  } finally {
    void context.close().catch(() => undefined);
  }
}
