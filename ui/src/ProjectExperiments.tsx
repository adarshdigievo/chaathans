import { DestinationField } from "./DestinationField";
import { useState } from "react";
import { DisclosureSummary } from "./controls";
import { folderQualifiers } from "./projectTree";
import type { Project, Watch } from "./types";

type Mode = NonNullable<Project["local_experiments"]>;

function allowed(project: Project) {
  return project.experiments_enabled ?? (project.initiative === "high");
}

export function ProjectExperiments({project, paused, save, openWatches}: {
  project: Project; paused: boolean; save: (mode: Mode) => Promise<void>; openWatches: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const mode = project.local_experiments ?? "inherit";
  const reason = project.initiative === "no" ? "Paused while workspace initiative is Off."
    : mode === "off" ? "Off for this project."
    : paused ? "The experiment watch is paused."
    : mode === "on" ? "On for this project. The agent can test improvements in a private copy."
    : allowed(project) ? "On by default at High workspace initiative for this role."
    : project.initiative === "low" ? "Off by default for contributors. You can turn experiments on for this checkout."
    : "Off by default at Medium workspace initiative.";
  return <div className="settings-row">
    <div><label htmlFor="project-local-experiments"><strong>Local experiments</strong></label>
      <p id="project-experiments-status">{reason}</p>
      {allowed(project) && !paused && <p>After 30 idle minutes, the agent looks for an improvement to test. An eval requested in two chats can run sooner when its files are free. {project.role.trim().toLowerCase() === "contributor"
        ? "Contributor watches still follow only your own pull requests." : "Your GitHub role still controls which issues and pull requests you follow."}</p>}
      {paused && allowed(project) && <button type="button" className="secondary" onClick={openWatches}>View experiment watch</button>}
    </div>
    <select id="project-local-experiments" aria-describedby="project-experiments-status" disabled={saving} value={mode}
      onChange={async event => {
        setSaving(true);
        try { await save(event.target.value as Mode); } finally { setSaving(false); }
      }}>
      <option value="inherit">Use default</option>
      <option value="on">On for this project</option>
      <option value="off">Off for this project</option>
    </select>
  </div>;
}

export function ExperimentCoverage({projects, watches, save, openWatches}: {
  projects: Project[]; watches: Watch[]; save: (id:string, mode: Mode)=>Promise<void>; openWatches: (id:string)=>void;
}) {
  const [selected, setSelected] = useState("");
  const paused = new Set(watches.filter(w => w.kind === "initiative" && !w.enabled).map(w => w.project_id));
  const eligible = projects.filter(p => allowed(p) && !paused.has(p.id));
  const other = projects.filter(p => !allowed(p) || paused.has(p.id));
  const project = projects.find(p => p.id === selected);
  const qualifiers = folderQualifiers(projects);
  return <details className="settings-group">
    <DisclosureSummary><span className="section-summary"><strong>Local experiments</strong>
      {eligible.length > 0 && <small>{eligible.slice(0,3).map(p=>p.name).join(", ")}{eligible.length>3 ? " +"+(eligible.length-3)+" more" : ""}</small>}
    </span><span className="meta">{eligible.length} of {projects.length} projects eligible</span></DisclosureSummary>
    {projects.length ? <>
      <DestinationField label="Project" value={project?.id ?? ""} change={setSelected} groups={[
        {choices:[{id:"",name:"Choose a project…"}]},
        ...([["Eligible",eligible],["Ineligible",other]] as const).map(([label,rows])=>({label,
          choices:rows.sort((a,b)=>a.name.localeCompare(b.name)).map(p=>({id:p.id,
            name:p.name+(qualifiers.get(p.id) ? " · "+qualifiers.get(p.id) : ""),detail:p.path}))})),
      ]}/>
      {project && <><p className="meta">GitHub role · {project.role}</p>
        <ProjectExperiments key={project.id} project={project} paused={paused.has(project.id)}
          save={mode=>save(project.id,mode)} openWatches={()=>openWatches(project.id)}/></>}
    </> : <p className="meta">Open a project to configure local experiments.</p>}
  </details>;
}
