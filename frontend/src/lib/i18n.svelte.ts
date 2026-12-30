// Interface language. The English text in the code is the key: t("Save").
// de.ts holds the German for every such text, and t() only accepts texts that
// are in there, so `npm run check` fails when a translation is missing.
//
// The server always answers (and stores) English, because one job is read by
// browsers in different languages; serverText() translates it for display.
import { de } from "./de";
import deServer from "./de.server.json";

export type Lang = "en" | "de";
export type Msg = keyof typeof de;
export type Params = Record<string, string | number>;

export const LANGUAGES: { key: Lang; label: string }[] = [
  { key: "en", label: "English" },
  { key: "de", label: "Deutsch" },
];

const LS_LANG = "pixcut.lang";

function initialLang(): Lang {
  const saved = localStorage.getItem(LS_LANG);
  if (saved === "en" || saved === "de") return saved;
  for (const l of navigator.languages ?? [navigator.language]) {
    if (/^de\b/i.test(l)) return "de";
    if (/^en\b/i.test(l)) return "en";
  }
  return "en";
}

class I18n {
  lang = $state<Lang>(initialLang());
}
export const i18n = new I18n();
document.documentElement.lang = i18n.lang;

export function setLang(lang: Lang) {
  i18n.lang = lang;
  localStorage.setItem(LS_LANG, lang);
  document.documentElement.lang = lang;
}

function fill(text: string, params?: Params): string {
  if (!params) return text;
  return text.replace(/\{(\w+)\}/g, (all, k) => {
    const v = params[k];
    return v === undefined ? all : typeof v === "number" ? num(v) : v;
  });
}

export function t(msg: Msg, params?: Params): string {
  return fill(i18n.lang === "de" ? de[msg] : msg, params);
}

/** Singular or plural, by ``n``, which is also available as {n}. */
export function tn(n: number, one: Msg, other: Msg, params?: Params): string {
  return t(n === 1 ? one : other, { n, ...params });
}

// ---------------------------------------------------------------- numbers, dates
/** The browser's own regional variant (en-GB, de-AT, ...) of the chosen language. */
function locale(): string {
  const own = navigator.languages?.find((l) => l.toLowerCase().startsWith(i18n.lang));
  return own ?? (i18n.lang === "de" ? "de-DE" : "en-GB");
}

/** A number for display (not for input fields), optionally with fixed decimals. */
export function num(n: number, decimals?: number): string {
  const s = decimals === undefined ? String(n) : n.toFixed(decimals);
  return i18n.lang === "de" ? s.replace(".", ",") : s;
}

export function dateTime(seconds: number, opts?: Intl.DateTimeFormatOptions): string {
  return new Date(seconds * 1000).toLocaleString(locale(), opts);
}

export function clock(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
}

// ---------------------------------------------------------------- server messages
const exact = new Map<string, string>(Object.entries(deServer));

interface Template {
  strict: RegExp; // placeholders do not span a ";" (the separator of joined messages)
  loose: RegExp;
  names: string[];
  text: string;
}

const templates: Template[] = Object.entries(deServer)
  .filter(([en]) => en.includes("{"))
  // most specific first
  .sort(([a], [b]) => literalLength(b) - literalLength(a))
  .map(([en, text]) => {
    const names: string[] = [];
    const parts = en.split(/\{(\w+)\}/).map((p, i) => {
      if (i % 2 === 0) return { lit: p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") };
      names.push(p);
      return { lit: null };
    });
    const build = (any: string) => new RegExp(`^${parts.map((p) => p.lit ?? `(${any})`).join("")}$`);
    return { strict: build("[^;]*?"), loose: build("[\\s\\S]*?"), names, text };
  });

function literalLength(s: string): number {
  return s.replace(/\{\w+\}/g, "").length;
}

function german(s: string): string | null {
  const hit = exact.get(s);
  if (hit !== undefined) return hit;
  const byTemplate = (kind: "strict" | "loose") => {
    for (const tpl of templates) {
      const m = tpl[kind].exec(s);
      if (m) return fill(tpl.text, Object.fromEntries(tpl.names.map((n, i) => [n, germanPart(m[i + 1])])));
    }
    return null;
  };
  const whole = byTemplate("strict");
  if (whole !== null) return whole;
  // several messages joined by the server
  for (const [split, glue] of [[/ {2}(?=Error \d+: )/, "  "], [/; /, "; "]] as const) {
    const parts = s.split(split);
    if (parts.length < 2) continue;
    const out = parts.map(german);
    if (out.every((p) => p !== null)) return out.join(glue);
  }
  return byTemplate("loose");
}

function germanPart(s: string): string {
  if (/^[\d.]+( mm( × [\d.]+ mm)?)?$/.test(s)) return s.replace(/(\d)\.(\d)/g, "$1,$2");
  return german(s) ?? s;
}

/** A message from the server or the printer in the chosen language. Unknown
 * texts (free text, new firmware messages) are shown as they are. */
export function serverText(s: string | null | undefined): string {
  if (!s) return "";
  return i18n.lang === "de" ? (german(s) ?? s) : s;
}

export function mediaLabel(media: { key: string; label: string }[] | undefined, key: string): string {
  return serverText(media?.find((m) => m.key === key)?.label ?? key);
}
