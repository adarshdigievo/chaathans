import { Activity, Bell, Files, GitCompare, LayoutDashboard } from "lucide-react";
import { routeHash, type Project, type Route } from "./types";
import "./project-navigation.css";

const destinations = [
  ["project", "Overview", LayoutDashboard],
  ["files", "Files", Files],
  ["changes", "Changes", GitCompare],
  ["watches", "Watches", Bell],
  ["activity", "Activity", Activity],
] as const;

export function isProjectPage(view: Route["view"]) {
  return destinations.some(([id]) => id === view);
}

export function ProjectNavigation({ project, checkoutId, view, go }: {
  project?: Project; checkoutId?: string; view: Route["view"]; go: (route: Route) => void;
}) {
  if (!project || !isProjectPage(view)) return null;
  return <nav className="project-navigation" aria-label="Project navigation">
    <div>{destinations.map(([id, label, Icon]) => {
      const route = {view: id, project: project.id, chat: id === "files" || id === "changes" ? checkoutId : undefined};
      return <a key={id} href={routeHash(route)} aria-current={view === id ? "page" : undefined}
        onClick={event => {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
          event.preventDefault();
          if (id !== view) go(route);
        }}>
        <Icon aria-hidden="true" />{label}
      </a>;
    })}</div>
  </nav>;
}
