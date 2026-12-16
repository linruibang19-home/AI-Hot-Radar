import { followUpHref } from "@/lib/reading-links";

export function FollowUpLink({ title }: { title: string }) {
  return (
    <a href={followUpHref(title)} className="follow-up" aria-label={`追问「${title}」`}>
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 4h18v13H9l-6 4zM7 9h10m-10 4h6" />
      </svg>
      追问
    </a>
  );
}
