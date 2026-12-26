/** Models の一覧は、入っていないエンジンには聞かない（2026-12-23 から）。検証用の環境にはエンジンが無いので、
 *  /models/runtime-environment の見本の返事に「入っているエンジン」を足して使う。 */
type RuntimeEnv = { runtimes?: { runtime: string }[]; policy?: Record<string, unknown> };

export function withRuntimes<T extends RuntimeEnv>(env: T, ...ids: string[]): T {
  const have = new Set((env.runtimes ?? []).map((item) => item.runtime));
  const more = ids.filter((id) => !have.has(id)).map((id) => ({ id, runtime: id, label: id, installed: true, available: true }));
  return { ...env, runtimes: [...(env.runtimes ?? []), ...more] };
}
