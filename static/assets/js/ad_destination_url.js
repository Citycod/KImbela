(function (root) {
  function normalizeAdDestinationUrl(value) {
    if (typeof value !== 'string' || !value || /[\s\\\u0000-\u001f]/.test(value)) return null;
    const hasScheme = /^[a-z][a-z0-9+.-]*:/i.test(value);
    if (hasScheme && !/^https?:\/\//i.test(value)) return null;
    if (!hasScheme && /^[/.]/.test(value)) return null;
    const normalized = hasScheme ? value : `https://${value}`;
    try {
      const parsed = new URL(normalized);
      const authority = normalized.slice(normalized.indexOf('://') + 3).split(/[/?#]/, 1)[0];
      if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname ||
          authority.includes('@') || authority.includes('%') || authority.endsWith(':')) return null;
      const domain = /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/i;
      const closingBracket = authority.indexOf(']');
      const host = authority.startsWith('[') && closingBracket !== -1
        ? authority.slice(0, closingBracket + 1)
        : authority.split(':', 1)[0];
      const ipv6 = host.startsWith('[') && host.endsWith(']') && parsed.hostname.startsWith('[');
      const ipv4 = /^\d{1,3}(?:\.\d{1,3}){3}$/.test(host) && parsed.hostname === host;
      const publicDomain = domain.test(host) && parsed.hostname.toLowerCase() === host.toLowerCase();
      if (!publicDomain && !(hasScheme && (ipv4 || ipv6))) return null;
      return normalized;
    } catch (_) {
      return null;
    }
  }

  root.normalizeAdDestinationUrl = normalizeAdDestinationUrl;
  if (typeof module !== 'undefined' && module.exports) module.exports = normalizeAdDestinationUrl;
})(typeof window !== 'undefined' ? window : globalThis);
