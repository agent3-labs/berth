// How numbers and times are worded. Shared by the extension and by the page
// it shows, so a figure reads the same in the side bar and in a chart.
//
// Loaded two ways: with require() in the extension, and as a plain script in
// the page, where it becomes window.BerthFormat.

(function (root, build) {
  if (typeof module === "object" && module.exports) module.exports = build();
  else /** @type {any} */ (root).BerthFormat = build();
})(typeof self !== "undefined" ? self : this, function () {
  const BYTE_UNITS = ["B", "kB", "MB", "GB", "TB"];

  /** 8589934592 -> "8.0 GB". Binary steps, the way memory and disks are sold. */
  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return "-";
    let value = Math.abs(bytes);
    let unit = 0;
    while (value >= 1024 && unit < BYTE_UNITS.length - 1) {
      value /= 1024;
      unit += 1;
    }
    const digits = unit === 0 || value >= 100 ? 0 : 1;
    return `${bytes < 0 ? "-" : ""}${value.toFixed(digits)} ${BYTE_UNITS[unit]}`;
  }

  function formatRate(bytesPerSecond) {
    return bytesPerSecond === null || bytesPerSecond === undefined ? "-" : `${formatBytes(bytesPerSecond)}/s`;
  }

  function formatPercent(percent) {
    if (percent === null || percent === undefined || Number.isNaN(percent)) return "-";
    // One decimal below ten, where it tells 0.1 from 0.9, and none where it would only be ".0".
    return `${percent >= 10 ? Math.round(percent) : percent.toFixed(1).replace(/\.0$/, "")}%`;
  }

  function formatMilliseconds(milliseconds) {
    if (milliseconds === null || milliseconds === undefined) return "-";
    return milliseconds >= 1000 ? `${(milliseconds / 1000).toFixed(1)} s` : `${Math.round(milliseconds)} ms`;
  }

  /** 93784 -> "1d 2h". The two largest units, which is as exact as a glance needs. */
  function formatDuration(seconds) {
    if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "-";
    const whole = Math.max(0, Math.round(seconds));
    const days = Math.floor(whole / 86400);
    const hours = Math.floor((whole % 86400) / 3600);
    const minutes = Math.floor((whole % 3600) / 60);
    if (days > 0) return hours > 0 ? `${days}d ${hours}h` : `${days}d`;
    if (hours > 0) return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`;
    if (minutes > 0) return `${minutes}m`;
    return `${whole}s`;
  }

  /** How long ago a moment was, from an ISO time. "just now" under ten seconds. */
  function formatAge(isoTime, nowMs) {
    if (!isoTime) return "never";
    const seconds = (nowMs - Date.parse(isoTime)) / 1000;
    if (Number.isNaN(seconds)) return "-";
    return seconds < 10 ? "just now" : `${formatDuration(seconds)} ago`;
  }

  /** A value in the unit a chart or tile names: "percent", "bytes", "rate", "ms" or "count". */
  function formatValue(value, unit) {
    if (unit === "percent") return formatPercent(value);
    if (unit === "bytes") return formatBytes(value);
    if (unit === "rate") return formatRate(value);
    if (unit === "ms") return formatMilliseconds(value);
    if (value === null || value === undefined) return "-";
    return String(Math.round(value * 100) / 100);
  }

  return { formatBytes, formatRate, formatPercent, formatMilliseconds, formatDuration, formatAge, formatValue };
});
