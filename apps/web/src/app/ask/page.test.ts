import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it, vi } from "vitest";

import { Sidebar } from "@/components/Sidebar";
import AskPage, { metadata } from "./page";

vi.mock("next/navigation", () => ({
  usePathname: () => "/ask",
  useRouter: () => ({}),
}));

it("keeps the RAG name consistent across the existing ask route, heading and page title", () => {
  const sidebar = renderToStaticMarkup(createElement(Sidebar));
  expect(sidebar).toMatch(/<a [^>]*href="\/ask"[^>]*>.*?RAG 问答.*?<\/a>/);
  expect(metadata.title).toBe("RAG 问答");
  expect(renderToStaticMarkup(createElement(AskPage))).toMatch(/<h1[^>]*>RAG 问答<\/h1>/);
});
