"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";

type Entry = { href: string; title: string };
type Preferences = { compact: boolean; saved: Entry[]; topics: Entry[] };

// The App Router observes native history updates without reloading the feed.
export function useBoardFilter(labels: string[]) {
  const requested = useSearchParams().get("view");
  const active = requested && labels.includes(requested) ? requested : labels[0];
  return [active, (name: string) => setReadingFilters({ view: name === labels[0] ? "" : name })] as const;
}

export function setReadingFilters(filters: { view?: string; day?: string; source?: string }) {
  const url = new URL(window.location.href);
  for (const [key, value] of Object.entries(filters)) {
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
  }
  if (url.href !== window.location.href) window.history.pushState(null, "", url.href);
}

export function readingExport({ saved, topics }: Pick<Preferences, "saved" | "topics">) {
  const copy = ({ title, href }: Entry) => ({ title, href });
  return JSON.stringify({ version: 1, saved: saved.map(copy), topics: topics.map(copy) }, null, 2);
}

function downloadShelf() {
  const link = document.createElement("a");
  const file = new Blob([readingExport(read())], { type: "application/json" });
  const url = URL.createObjectURL(file);
  link.href = url;
  link.download = "AI-Hot-Radar.json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
const empty: Preferences = { compact: false, saved: [], topics: [] };
const key = "ahr.reading.v1";
let snapshot = empty;
let loaded = false;
let volatile = false;
const listeners = new Set<() => void>();

function validEntries(value: unknown, topic: boolean): Entry[] {
  if (!Array.isArray(value)) return [];
  return value.filter(v => v && typeof v.title === "string" && typeof v.href === "string"
    && (topic ? /^\/(?:topics\/|vendors\/|items\?category=type%3A)/ : /^\/items\//).test(v.href)).slice(0, 250);
}

function read() {
  if (!loaded) {
    loaded = true;
    try {
      const p = JSON.parse(localStorage.getItem(key) || "{}");
      snapshot = { compact: p?.compact === true, saved: validEntries(p?.saved, false), topics: validEntries(p?.topics, true) };
    } catch { snapshot = empty; }
  }
  return snapshot;
}
function subscribe(notify: () => void) {
  listeners.add(notify);
  return () => { listeners.delete(notify); };
}
function update(p: Partial<Preferences>) {
  snapshot = { ...read(), ...p };
  try { localStorage.setItem(key, JSON.stringify(snapshot)); volatile = false; }
  catch { volatile = true; }
  listeners.forEach(fn => fn());
}
function usePrefs() {
  return useSyncExternalStore(subscribe, read, () => empty);
}
export function Bookmark({ href, title, topic = false }: Entry & { topic?: boolean }) {
  const kind = topic ? "topics" : "saved";
  const list = usePrefs()[kind];
  const active = list.some(v => v.href === href);
  const label = (active ? "取消" : "") + (topic ? "关注" : "收藏");
  function toggle() {
    const prior = read()[kind];
    const next = active ? prior.filter(v => v.href !== href) : [{ title, href }, ...prior].slice(0, 250);
    update({ [kind]: next });
  }
  return <button type="button" className="reader-save" title={label} aria-pressed={active}
    aria-label={label + "「" + title + "」"} onClick={toggle}>
    <svg width="18" height="18" viewBox="0 0 24 24" strokeWidth="1.7" stroke="currentColor" fill={active && !topic ? "currentColor" : "none"} aria-hidden="true">
      <path d={topic ? active ? "M4 12l5 5L20 6" : "M12 4v16M4 12h16" : "M5 4h14v17l-7-5-7 5z"} />
    </svg>
  </button>;
}

export function Density() {
  const { compact } = usePrefs();
  useEffect(() => {
    document.documentElement.toggleAttribute("data-compact", compact);
    return () => { document.documentElement.removeAttribute("data-compact"); };
  }, [compact]);
  return <div className="density" role="group" aria-label="阅读密度">
    {["舒展", "紧凑"].map((text, i) => <button type="button" key={text}
      aria-pressed={compact === Boolean(i)} onClick={() => update({ compact: Boolean(i) })}>{text}</button>)}
  </div>;
}

export function ReaderShelf() {
  const { saved, topics } = usePrefs();
  const [tab, setTab] = useState<"topics" | "saved">("saved");
  const ref = useRef<HTMLDialogElement>(null);
  const list = tab === "saved" ? saved : topics;
  useEffect(() => {
    function sync(event: StorageEvent) {
      if (event.key === key || event.key === null) {
        loaded = false;
        listeners.forEach(fn => fn());
      }
    }
    function focus(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k" && !ref.current?.open) {
        const input = document.querySelector<HTMLInputElement>(".radar-head input[type=search]");
        if (input) { event.preventDefault(); input.focus(); input.select(); }
      }
    }
    window.addEventListener("storage", sync);
    window.addEventListener("keydown", focus);
    return () => { window.removeEventListener("storage", sync); window.removeEventListener("keydown", focus); };
  }, []);
  return <div className="reader-shelf">
    <button type="button" className="shelf-open" onClick={() => ref.current?.showModal()}>
      <svg width="18" height="18" viewBox="0 0 24 24" strokeWidth="1.7" stroke="currentColor" fill="none" aria-hidden="true"><path d="M5 4h14v17l-7-5-7 5z" /></svg>
      我的收藏 <span>{saved.length}</span>
    </button>
    <small>{volatile ? "浏览器存储不可用，仅本次有效" : "收藏与关注保存在本机"}</small>
    <dialog ref={ref} aria-label="收藏与关注" className="shelf-popup">
      <div className="radar-bar">
        <button type="button" aria-pressed={tab === "saved"} onClick={() => setTab("saved")}>我的收藏 · {saved.length}</button>
        <button type="button" aria-pressed={tab === "topics"} onClick={() => setTab("topics")}>主题关注 · {topics.length}</button>
        <button type="button" onClick={() => ref.current?.close()}>关闭</button>
      </div>
      {!list.length && <p>{tab === "saved" ? "点击动态旁的书签，稍后在这里阅读。" : "在主题地图中点击加号，关注你感兴趣的主题。"}</p>}
      {list.map(v => <div key={v.href}><Link href={v.href} onClick={() => ref.current?.close()}>{v.title}</Link><Bookmark {...v} topic={tab === "topics"} /></div>)}
      <div>
        <small>仅保存在当前浏览器，每类最多保留最近 250 项。</small>
        {(saved.length > 0 || topics.length > 0) &&
          <button type="button" className="read-retry" onClick={downloadShelf}>导出收藏与关注</button>}
      </div>
    </dialog>
  </div>;
}

export function useTopicLinks() {
  return usePrefs().topics;
}
