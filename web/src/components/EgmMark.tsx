/** EGM 官方标识（egm.dev favicon）：象头 + 金鱼。 */
export default function EgmMark({ size = 14 }: { size?: number }) {
  return (
    <svg viewBox="1.5 1.5 21 21" width={size} height={size} aria-hidden="true" style={{ verticalAlign: "-2px" }}>
      <g fill="var(--brand-blue)" stroke="var(--brand-blue)" strokeWidth={2.4} strokeLinecap="round" strokeLinejoin="round">
        <path
          stroke="none"
          d="M10.30,6.80 A5.20,5.20 0 0 0 10.30,17.20 A1.20,1.20 0 0 0 11.50,16.00 L11.50,8.00 A1.20,1.20 0 0 0 10.30,6.80Z"
        />
        <path fill="none" d="M7.20,12.00 C6.80,14.60 3.40,14.70 3.20,12.60 C3.10,11.20 3.30,10.20 3.60,9.40" />
      </g>
      <g fill="var(--brand-orange)" stroke="var(--brand-orange)" strokeWidth={2.4} strokeLinecap="round" strokeLinejoin="round">
        <path
          stroke="none"
          d="M13.70,6.80 A5.20,5.20 0 0 1 13.70,17.20 A1.20,1.20 0 0 1 12.50,16.00 L12.50,8.00 A1.20,1.20 0 0 1 13.70,6.80Z"
        />
        <path
          fill="none"
          d="M16.80,12.00 L18.00,12.00 C18.80,12.00 19.40,10.60 20.90,9.40 M18.00,12.00 C18.80,12.00 19.40,13.40 20.90,14.60"
        />
      </g>
    </svg>
  );
}
