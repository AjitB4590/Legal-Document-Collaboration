import React from "react";

interface BrandLogoProps {
  tone?: "light" | "dark";
  subtitle?: string;
  compact?: boolean;
}

export function BrandLogo({
  tone = "light",
  subtitle = "COLLABORATIVE LEGAL WORKSPACE",
  compact = false,
}: BrandLogoProps) {
  const titleColor = tone === "light" ? "#ffffff" : "#0b1528";
  const subColor = tone === "light" ? "rgba(203, 213, 225, 0.78)" : "#64748b";

  return (
    <div className={`vaidh-brand ${compact ? "vaidh-brand-compact" : ""}`}>
      <div className="vaidh-logo-box" aria-hidden="true">
        <svg
          width={compact ? 18 : 22}
          height={compact ? 18 : 22}
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <path d="M12 3v18" />
          <path d="M7 21h10" />
          <path d="M3 7h18" />
          <path d="M6 7l-3 7a3 3 0 0 0 6 0L6 7z" />
          <path d="M18 7l-3 7a3 3 0 0 0 6 0l-3-7z" />
        </svg>
      </div>
      <div className="vaidh-brand-text">
        <span className="vaidh-wordmark" style={{ color: titleColor }}>
          VAIDH
        </span>
        {!compact && subtitle ? (
          <span className="vaidh-subtitle" style={{ color: subColor }}>
            {subtitle}
          </span>
        ) : null}
      </div>
    </div>
  );
}

const AVATAR_PALETTE = [
  "#2563eb", // blue
  "#1d4ed8", // royal
  "#0f766e", // teal
  "#7c3aed", // violet
  "#b45309", // amber-brown
  "#0369a1", // sky
];

export function userInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

export function avatarColorFor(seed: string): string {
  const s = seed.toLowerCase();
  if (s.includes("maya")) return "#1e3a8a";
  if (s.includes("arjun")) return "#2563eb";
  if (s.includes("nisha")) return "#0f766e";
  if (s.includes("kabir")) return "#7c3aed";
  if (s.includes("leena")) return "#b45309";
  let h = 0;
  for (let i = 0; i < s.length; i += 1) {
    h = (h * 31 + s.charCodeAt(i)) >>> 0;
  }
  return AVATAR_PALETTE[h % AVATAR_PALETTE.length];
}

export function UserAvatar({
  name,
  size = 34,
  color,
}: {
  name: string;
  size?: number;
  color?: string;
}) {
  return (
    <span
      className="vaidh-avatar"
      style={{
        width: size,
        height: size,
        fontSize: Math.max(11, Math.round(size * 0.36)),
        background: color ?? avatarColorFor(name),
      }}
      aria-hidden="true"
    >
      {userInitials(name)}
    </span>
  );
}
