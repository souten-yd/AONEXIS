/** アプリのマーク（重なる枠。2026-12-21 利用者が選んだ A 案）。
 * 同じ形: public/favicon.svg と icon-*.png（scripts/brand-icons.py で作る）。 */
export function Logo({ size = 28, className = "" }: { size?: number; className?: string }) {
  return (
    <svg viewBox="157 55 443 444" width={size} height={size} className={className} role="img" aria-label="Control Deck">
      <rect x="157" y="55" width="443" height="444" rx="98" fill="#0a1530" />
      <path fill="#1772ff" d="M320 127H528V326L487 368V169H277Z" />
      <path fill="#55b2ff" d="M273 192H467V360L430 398V232H233Z" />
      <path fill="#0d58d8" d="M233 232H267V386H430V398L408 420H233Z" />
      <path fill="#6eeace" d="M318 248H416V340L380 377V287H279Z" />
    </svg>
  );
}
