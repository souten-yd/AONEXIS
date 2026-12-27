/** Files の画面（携帯・1360px 未満の一覧と、PC の机）が共に使う型・種類の判定・下見。 */
import { useMachine } from "../../api/machine";

export interface Entry {
  name: string;
  path: string;
  is_dir: boolean;
  is_symlink: boolean;
  size: number;
  mtime: number;
  hidden: boolean;
}

export const TEXT_EXT = /\.(txt|md|json|ya?ml|toml|ini|cfg|conf|py|sh|js|ts|tsx|jsx|css|html|xml|csv|log|env|service|sql|rs|go|c|h|cpp)$/i;
export const IMAGE_EXT = /\.(png|jpe?g|gif|webp|svg|ico|bmp)$/i;
export const PDF_EXT = /\.pdf$/i;
export const AUDIO_EXT = /\.(mp3|m4a|aac|wav|flac|oga|ogg|opus)$/i;
export const VIDEO_EXT = /\.(mp4|m4v|webm|ogv|mov)$/i;
export const ARCHIVE_EXT = /\.(zip|tar\.gz|tgz)$/i;

/** ファイルマネージャーの開始位置。許可ルート全部ではない。 */
export interface Preset {
  id: string;
  label: string;
  path: string;
}

export function isPreviewable(name: string) {
  return IMAGE_EXT.test(name) || PDF_EXT.test(name) || AUDIO_EXT.test(name) || VIDEO_EXT.test(name);
}

export function FilePreview({ entry }: { entry: Entry }) {
  const source = useMachine().url(`/files/preview?path=${encodeURIComponent(entry.path)}`);
  if (PDF_EXT.test(entry.name)) {
    return <iframe title={`${entry.name} PDF preview`} src={source} sandbox="" className="h-full min-h-[60dvh] w-full rounded-lg border border-zinc-200 bg-white dark:border-zinc-700" />;
  }
  if (AUDIO_EXT.test(entry.name)) {
    return (
      <div className="grid h-full min-h-48 place-items-center">
        <audio aria-label={`${entry.name} audio preview`} src={source} controls preload="metadata" className="w-full" />
      </div>
    );
  }
  if (VIDEO_EXT.test(entry.name)) {
    return <video aria-label={`${entry.name} video preview`} src={source} controls preload="metadata" className="mx-auto max-h-full max-w-full rounded-lg bg-black" />;
  }
  return <img src={source} alt={entry.name} className="mx-auto max-h-full max-w-full rounded-lg object-contain" />;
}
