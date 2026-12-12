import type { Project } from "./types";

export function chatAge(stamp: string) {
  const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(stamp)) / 60_000));
  if (!Number.isFinite(minutes)) return "";
  if (minutes < 1) return "now";
  if (minutes < 60) return minutes + "m";
  if (minutes < 1440) return Math.floor(minutes / 60) + "h";
  return Math.floor(minutes / 1440) + "d";
}

export function folderPreferences(): Record<string, boolean> {
  try {
    const saved = JSON.parse(localStorage.getItem("chaathans.expandedProjects") || "{}");
    if (saved && typeof saved === "object" && !Array.isArray(saved))
      return Object.fromEntries(Object.entries(saved).filter(([, value]) => typeof value === "boolean")) as Record<string, boolean>;
  } catch {}
  return {};
}

/** Only duplicate display names need a parent path in the tree. */
export function folderQualifiers(projects: Project[]) {
  const byName = new Map<string, Project[]>();
  for (const project of projects) {
    const key = project.name.toLowerCase();
    const group = byName.get(key);
    if (group) group.push(project);
    else byName.set(key, [project]);
  }
  const labels = new Map<string, string>();
  for (const group of byName.values()) {
    if (group.length < 2) continue;
    const parents = group.map(project => {
      const parts = project.path.split(/[\\/]/).filter(Boolean);
      if (parts.at(-1)?.toLowerCase() === project.name.toLowerCase()) parts.pop();
      return parts;
    });
    group.forEach((project, index) => {
      const parts = parents[index];
      let depth = 1;
      let suffix = parts.slice(-depth).join("/");
      while (depth < parts.length && parents.some((other, i) => i !== index && other.slice(-depth).join("/") === suffix)) {
        depth += 1;
        suffix = parts.slice(-depth).join("/");
      }
      labels.set(project.id, suffix || project.path);
    });
  }
  return labels;
}
