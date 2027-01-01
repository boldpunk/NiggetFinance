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

// body: ничего — чтение, объект — JSON, Blob — запись голоса или фото как есть
async function request(path, body) {
  const file = body instanceof Blob;
  let r;
  try {
    r = await fetch("/api/" + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: "tma " + initData, ...(body === undefined ? {} : { "Content-Type": file ? body.type : "application/json" }) },
      body: body === undefined || file ? body : JSON.stringify(body),
      signal: AbortSignal.timeout?.(file ? 110000 : 30000),
    });
  } catch { throw new ApiError("Нет связи. Проверьте интернет и попробуйте ещё раз.", 0); }
  if (r.ok) return r;
  const data = await r.json().catch(() => ({}));
  throw new ApiError(data.error || "Сервер не отвечает. Попробуйте через минуту.", r.status);
}
export const api = async (path, body) => (await request(path, body)).json().catch(() => ({}));

const shots = new Map();  // загруженные фото: повторный показ без запроса
export async function photoUrl(path) {
  if (!shots.has(path)) shots.set(path, URL.createObjectURL(await (await request(path)).blob()));
  return shots.get(path);
}

// ---------------------------------------------------------------- фото и микрофон

let picker = null;
/** Камера или галерея телефона. Если человек передумал, обещание просто не исполнится. */
export const pickPhoto = () => new Promise(resolve => {
  picker?.remove();
  picker = h("input", { type: "file", accept: "image/*", hidden: true, onchange: e => e.target.files[0] && resolve(e.target.files[0]) });
  document.body.append(picker); picker.click();
});

/** Снимок с камеры весит 5-10 МБ; для чека хватает JPEG до 2400 точек. */
export async function shrink(file) {
  const url = URL.createObjectURL(file);
  try {
    const img = new Image(); img.src = url; await img.decode();
    const k = Math.min(1, 2400 / Math.max(img.naturalWidth, img.naturalHeight)), c = document.createElement("canvas");
    c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
    const g = c.getContext("2d"); g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height); g.drawImage(img, 0, 0, c.width, c.height);
    const blob = await new Promise(r => c.toBlob(r, "image/jpeg", 0.85));
    if (!blob) throw new Error();
    return blob;
  } catch { throw new ApiError("Не получилось открыть фото. Выберите другой снимок.", 0); } finally { URL.revokeObjectURL(url); }
}

/** Запись с микрофона: {stop() → Blob, cancel()}. */
export async function record() {
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) throw new ApiError("Здесь микрофон недоступен. Отправьте голосовое в чат с ботом.", 0);
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
  catch { throw new ApiError("Нет доступа к микрофону. Разрешите его для Telegram в настройках телефона или отправьте голосовое в чат.", 0); }
  const rec = new MediaRecorder(stream), parts = [], off = () => stream.getTracks().forEach(t => t.stop());
  rec.ondataavailable = e => parts.push(e.data);
  rec.start();
  return {
    stop: () => new Promise(resolve => { rec.onstop = () => { off(); resolve(toWav(new Blob(parts, { type: rec.mimeType.split(";")[0] }))); }; rec.stop(); }),
    cancel: () => { rec.onstop = null; if (rec.state !== "inactive") rec.stop(); off(); },
  };
}

/** Телефоны пишут звук в разных форматах, WAV 16 кГц распознаётся всегда. Не вышло — отправляем как записано. */
async function toWav(blob) {
  try {
    const a = await new OfflineAudioContext(1, 1, 16000).decodeAudioData(await blob.arrayBuffer());
    const ch = Array.from({ length: a.numberOfChannels }, (_, i) => a.getChannelData(i)), v = new DataView(new ArrayBuffer(44 + a.length * 2));
    const text = (at, s) => [...s].forEach((c, i) => v.setUint8(at + i, c.charCodeAt(0)));
    text(0, "RIFF"); v.setUint32(4, 36 + a.length * 2, true); text(8, "WAVEfmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); text(36, "data"); v.setUint32(40, a.length * 2, true);
    for (let i = 0; i < a.length; i++) v.setInt16(44 + i * 2, Math.max(-1, Math.min(1, ch.reduce((s, c) => s + c[i], 0) / ch.length)) * 32767, true);
    return new Blob([v], { type: "audio/wav" });
  } catch { return blob; }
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
  back: "M15 5l-7 7 7 7", mic: "M12 4a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V7a3 3 0 0 0-3-3zM6 11v1a6 6 0 0 0 12 0v-1M12 18v3",
  camera: "M4 8h3l2-3h6l2 3h3v11H4zM12 10a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7z", swap: "M8 4v15l-3-3M8 19l3-3M16 20V5l-3 3M16 5l3 3",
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
