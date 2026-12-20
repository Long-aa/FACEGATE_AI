/**
 * Shared enterprise email validation & quick domain suggestion helpers.
 * Supports single-level (@facegate.ai, @gmail.com) and multi-level corporate/academic
 * domains (@company.com.vn, @eaut.edu.vn, @corp.facegate.io, etc.).
 */

export const ENTERPRISE_EMAIL_REGEX =
  /^[A-Za-z0-9._%+\-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$/;

export const SUGGESTED_EMAIL_DOMAINS: readonly string[] = [
  "facegate.ai",
  "company.com.vn",
  "aiaccess.corp",
  "eaut.edu.vn",
  "gmail.com",
];

export function isValidEnterpriseEmail(email: string): boolean {
  const cleaned = (email || "").trim();
  if (!cleaned) return false;
  return ENTERPRISE_EMAIL_REGEX.test(cleaned);
}

export function slugifyNameForEmail(fullName: string): string {
  const ascii = (fullName || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/g, "d")
    .replace(/Đ/g, "D")
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, " ")
    .trim();

  const parts = ascii.split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "nhanvien";
  if (parts.length === 1) return parts[0];
  const last = parts[parts.length - 1];
  const first = parts[0];
  return `${last}.${first}`;
}

export function applyEmailDomainSuggestion(
  currentEmail: string,
  fullName: string,
  domain: string
): string {
  const cleanDomain = domain.replace(/^@+/, "").trim().toLowerCase();
  const trimmed = (currentEmail || "").trim();
  const atIdx = trimmed.indexOf("@");
  const localPart =
    atIdx > 0
      ? trimmed.slice(0, atIdx).replace(/\s+/g, "").toLowerCase()
      : trimmed && !trimmed.includes("@")
        ? trimmed.replace(/\s+/g, "").toLowerCase()
        : slugifyNameForEmail(fullName);

  return `${localPart || "nhanvien"}@${cleanDomain}`;
}
