/** Public titles only. Do not send the summary as evidence or auto-submit. */
export function followUpHref(title: string) {
  const topic = title.trim().replace(/\s+/g, " ");
  return "/ask?" + new URLSearchParams({ topic: Array.from(topic).slice(0, 128).join("") });
}

export function followUpDraft(search: string) {
  const title = new URLSearchParams(search).get("topic")?.trim().replace(/\s+/g, " ");
  return title ? `关于「${Array.from(title).slice(0, 128).join("")}」，原文确认了哪些关键信息？` : "";
}

export function feedPath(path: "/" | "/items", filters: { category?: string; q?: string; sort?: string; day?: string; source?: string }) {
  const search = new URLSearchParams();
  for (const key of ["category", "q", "sort"] as const) {
    const value = filters[key];
    if (value && typeof value === "string") search.set(key, value);
  }
  if (path === "/items") {
    if (filters.day && /^\d{4}-\d{2}-\d{2}$/.test(filters.day)) search.set("day", filters.day);
    if (filters.source && /^[\w.:-]{1,128}$/.test(filters.source)) search.set("source", filters.source);
  }
  return search.size ? path + "?" + search : path;
}

// Only rebuild known filters. Never turn query input into an arbitrary redirect.
export function feedReturn(from?: string) {
  if (typeof from !== "string") return null;
  const [path, query] = from.split("?", 2);
  if (path !== "/" && path !== "/items") return null;
  return {
    href: feedPath(path, Object.fromEntries(new URLSearchParams(query))),
    label: path === "/" ? "返回精选" : "返回全部动态",
  };
}
