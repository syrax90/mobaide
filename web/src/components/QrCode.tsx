import { useMemo } from 'react';
import { encodeQr } from '../lib/qrCode';

/** The light border around the code that a scanner needs, in modules. */
const QUIET_ZONE = 4;

interface QrCodeProps {
  /** The text to encode. It can hold a secret: it is drawn, never logged. */
  value: string;
  label: string;
}

/**
 * A QR code as one SVG path. Dark on white in every theme: scanners read a
 * dark code on a light ground.
 */
export function QrCode({ value, label }: QrCodeProps) {
  const { size, path } = useMemo(() => {
    const matrix = encodeQr(value);
    let d = '';
    matrix.modules.forEach((row, y) => {
      row.forEach((dark, x) => {
        if (dark) d += `M${String(x + QUIET_ZONE)} ${String(y + QUIET_ZONE)}h1v1h-1z`;
      });
    });
    return { size: matrix.size + QUIET_ZONE * 2, path: d };
  }, [value]);
  return (
    <svg
      className="qr-code"
      viewBox={`0 0 ${String(size)} ${String(size)}`}
      role="img"
      aria-label={label}
      shapeRendering="crispEdges"
    >
      <rect width={size} height={size} fill="#fff" />
      <path d={path} fill="#000" />
    </svg>
  );
}
