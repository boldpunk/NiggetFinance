// Мост к Telegram, запросы к API, форматирование, сборка DOM.
// Весь текст попадает на страницу через textContent: innerHTML не используется.

export const tg = window.Telegram?.WebApp;
const inTelegram = !!tg?.initData;
// запасной путь: если telegram.org не загрузился, подпись всё равно лежит в адресе
const initData = tg?.initData || new URLSearchParams(location.hash.slice(1)).get("tgWebAppData") || "";
const has = v => inTelegram && tg.isVersionAtLeast?.(v);

export function initTheme() {
  const apply = () => {
    const dark = inTelegram ? tg.colorScheme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    if (has("6.1")) {
      const paper = dark ? "#0E1411" : "#F4F6F2";
      tg.setHeaderColor(paper); tg.setBackgroundColor(paper);
      if (has("7.10")) tg.setBottomBarColor(dark ? "#151D19" : "#FFFFFF");
    }
  };
  apply();
  if (inTelegram) { tg.onEvent("themeChanged", apply); tg.ready(); tg.expand(); }
}

export const haptic = {
  tap: () => has("6.1") && tg.HapticFeedback.selectionChanged(),
  ok: () => has("6.1") && tg.HapticFeedback.notificationOccurred("success"),
  fail: () => has("6.1") && tg.HapticFeedback.notificationOccurred("error"),
};

export function guardClose(on) {
  if (has("6.2")) on ? tg.enableClosingConfirmation() : tg.disableClosingConfirmation();
  if (has("7.7")) on ? tg.disableVerticalSwipes() : tg.enableVerticalSwipes();
}

let backHandler = null;
if (has("6.1")) tg.BackButton.onClick(() => backHandler?.());
export function backButton(fn) {
  backHandler = fn;
  if (has("6.1")) fn ? tg.BackButton.show() : tg.BackButton.hide();
  return !has("6.1");  // true — нужна своя кнопка «Назад» на странице
}

/* Главная кнопка внизу экрана. Своя, а не MainButton: одинакова на телефоне, компьютере и в вебе. */
const bar = document.getElementById("action"), barBtn = bar.firstElementChild;
let action = null;
barBtn.addEventListener("click", () => action?.());
export function setAction(text, fn) {
  bar.hidden = !text;
  document.getElementById("screen").classList.toggle("has-action", !!text);
  document.getElementById("tabs").classList.toggle("covered", !!text);
  if (!text) { action = null; return; }
  barBtn.textContent = text; barBtn.disabled = !fn; action = fn;
}

// ---------------------------------------------------------------- запросы

export class ApiError extends Error { constructor(message, status) { super(message); this.status = status; } }

export async function api(path, body) {
  let r;
  try {
    r = await fetch("/api/" + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: "tma " + initData, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout?.(30000),
    });
  } catch { throw new ApiError("Нет связи. Проверьте интернет и попробуйте ещё раз.", 0); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(data.error || "Сервер не отвечает. Попробуйте через минуту.", r.status);
  return data;
}

// ---------------------------------------------------------------- DOM

export function h(tag, props, ...kids) {
  const [name, ...cls] = tag.split(".");
  const el = document.createElement(name || "div");
  if (cls.length) el.className = cls.join(" ");
  if (name === "button") el.type = "button";
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className += " " + v;
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(Infinity).filter(k => k != null && k !== false && k !== ""));
  return el;
}

const PATHS = {
  cash: "M4 7h16v12H4zM4 7l3-3h10l3 3M9 13h6", list: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01",
  plus: "M12 5v14M5 12h14", site: "M4 20V9l8-5 8 5v11M4 20h16M10 20v-6h4v6", report: "M4 20h16M7 20v-7M12 20V5M17 20v-10",
  warn: "M12 4 3 20h18zM12 10v4M12 17h.01", clock: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 8v4l3 2", close: "M6 6l12 12M18 6 6 18",
  back: "M15 5l-7 7 7 7",
};
export function icon(name) {
  const NS = "http://www.w3.org/2000/svg";
  const s = document.createElementNS(NS, "svg"), p = document.createElementNS(NS, "path");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true");
  p.setAttribute("d", PATHS[name]); s.append(p); return s;
}

export const seg = (options, value, onpick, cls = "") => h("div.seg", { class: cls, role: "group" }, options.map(([v, label]) =>
  h("button", { "aria-pressed": String(v === value), onclick: () => { haptic.tap(); onpick(v); } }, label)));

// ---------------------------------------------------------------- суммы и даты (строки, без дробных чисел)

const NB = "\u00a0", MINUS = "\u2212";
export const SIGN = { USD: "$", UZS: "сум" };
export const isZero = s => !s || /^-?0*(\.0*)?$/.test(s);
export const isNeg = s => !!s && s.startsWith("-") && !isZero(s);
export const abs = s => String(s).replace("-", "");
export function num(s) {
  const [int, frac = ""] = abs(s).split(".");
  return (isNeg(s) ? MINUS : "") + int.replace(/^0+(?=\d)/, "").replace(/\B(?=(\d{3})+$)/g, NB) + (/[1-9]/.test(frac) ? "." + frac.padEnd(2, "0") : "");
}
export const money = (s, c) => num(s) + NB + SIGN[c];
export const signed = (s, c, sign) => isZero(s) ? money("0", c) : sign + money(abs(s), c);
export const minus = (s, c) => signed(s, c, MINUS);
export const plus = (s, c) => signed(s, c, "+");
export const pairs = m => ["USD", "UZS"].filter(c => !isZero(m[c])).map(c => [c, m[c]]);

const MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"];
const WEEK = ["воскресенье", "понедельник", "вторник", "среда", "четверг", "пятница", "суббота"];
const utc = iso => new Date(iso + "T00:00:00Z");
export const shift = (iso, days) => { const d = utc(iso); d.setUTCDate(d.getUTCDate() + days); return d.toISOString().slice(0, 10); };
export const dayMonth = iso => `${+iso.slice(8)} ${MONTHS[+iso.slice(5, 7) - 1]}`;
export const weekday = iso => WEEK[utc(iso).getUTCDay()];
export const shortDate = iso => iso.slice(8) + "." + iso.slice(5, 7);
export function niceDay(iso, today) {
  if (iso === today) return "Сегодня";
  if (iso === shift(today, -1)) return "Вчера";
  return dayMonth(iso) + (iso.slice(0, 4) !== today.slice(0, 4) ? " " + iso.slice(0, 4) : "");
}
export const longDate = iso => `${dayMonth(iso)} ${iso.slice(0, 4)}`;
