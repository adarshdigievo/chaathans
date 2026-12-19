import { useProviderOptions } from "./useProviderOptions";
import { useState } from "react";
import { Plus } from "lucide-react";
import { Field } from "./controls";
import { ChoiceField } from "./Chat";
import {
  providerName,
  reviewerProfiles,
  type Project,
  type ReviewerProfile,
  type ReviewLoop,
  type State,
} from "./types";

function ProfileForm({
  profile,
  existing,
  providers,
  saving,
  onSave,
  onCancel,
}: {
  profile: ReviewerProfile;
  existing: string[];
  providers: State["providers"];
  saving: boolean;
  onSave: (profile: ReviewerProfile) => void;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState(profile);
  const ready = providers.filter((p) => p.review !== false);
  const catalog = useProviderOptions(providers.find(p => p.id === draft.provider), draft.model || "", true);
  const duplicate = existing.some(
    (n) => n.toLowerCase() === draft.name.trim().toLowerCase(),
  );
  return (
    <form
      className="review-profile-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (!saving && draft.name.trim() && !duplicate && ready.some(p => p.id === draft.provider))
          onSave({
            ...draft,
            name: draft.name.trim(),
            model: draft.model?.trim() || undefined,
            effort: draft.effort?.trim() || undefined,
          });
      }}
    >
      <Field label="Reviewer name">
        <input
          autoFocus
          required
          maxLength={64}
          value={draft.name}
          placeholder="Code quality"
          onChange={(e) => setDraft({ ...draft, name: e.target.value })}
        />
      </Field>
      <Field label="Review agent">
        <select
          aria-label="Review agent"
          required
          value={draft.provider}
          onChange={(e) =>
            setDraft({
              ...draft,
              provider: e.target.value,
              model: "",
              effort: "",
            })
          }
        >
          {!draft.provider && <option value="">Choose an agent</option>}
          {draft.provider && !ready.some(p => p.id === draft.provider) && (
            <option value={draft.provider} disabled>{draft.provider} (unavailable for review)</option>
          )}
          {ready.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name || p.id}
              {p.available ? "" : " (setup needed)"}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Reviewer model">
        <ChoiceField
          label="Reviewer model"
          value={draft.model || ""}
          choices={catalog.models}
          placeholder="Agent default"
          onCommit={(model) => setDraft({ ...draft, model, effort: "" })}
        />
      </Field>
      <Field label="Reviewer effort">
        <ChoiceField
          label="Reviewer effort"
          value={draft.effort || ""}
          choices={catalog.efforts}
          placeholder="Agent default"
          onCommit={(effort) => setDraft({ ...draft, effort })}
        />
      </Field>
      {catalog.detail && <p className="meta" role="status">{catalog.detail}</p>}
      <label className="settings-row">
        <span>Review complex work automatically</span>
        <input
          type="checkbox"
          checked={draft.automatic}
          onChange={(e) => setDraft({ ...draft, automatic: e.target.checked })}
        />
      </label>
      {duplicate && (
        <p className="inline-error" role="alert">
          Choose a distinct profile name.
        </p>
      )}
      <div className="dialog-actions">
        <button type="button" className="secondary" onClick={onCancel} disabled={saving}>
          Cancel
        </button>
        <button
          className="primary"
          disabled={saving || duplicate || !draft.name.trim() || !ready.some(p => p.id === draft.provider)}
        >
          Save reviewer
        </button>
      </div>
    </form>
  );
}

export function ReviewProfiles({
  data,
  project,
  save,
}: {
  data: State;
  project?: Project;
  save: (changes: object, onSaved: () => void) => Promise<void>;
}) {
  const profiles = reviewerProfiles(data.preferences, project);
  const inheritsReviewers = project && project.reviewer_profiles == null && !project.reviewer_provider;
  const [editing, setEditing] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const selected =
    editing == null
      ? null
      : profiles[editing] || {
          name: "",
          provider:
            data.providers.find((p) => p.review !== false && p.available)?.id ||
            "",
          automatic: false,
        };
  const loop = project?.review_loop ?? data.preferences.review_loop;
  const limit = loop?.limit ?? 3;
  const saveLoop = async (review_loop: ReviewLoop | null) => {
    if (saving) return;
    setSaving(true);
    try {
      await save({ review_loop }, () => {});
    } finally {
      setSaving(false);
    }
  };
  const act = async (value: ReviewerProfile[] | null) => {
    if (saving) return;
    setSaving(true);
    try {
      await save({ reviewer_profiles: value }, () => setEditing(null));
    } finally {
      setSaving(false);
    }
  };
  return (
    <div className="review-profiles">
      <div className="settings-row review-profiles-header">
        <div>
          {project && <strong>Reviewers</strong>}
          {project && <p>{inheritsReviewers ? "Using workspace reviewers" : "Choose who reviews work in this project."}</p>}
        </div>
        <div className="review-profile-actions">
          {project && !inheritsReviewers && (
            <button className="secondary" disabled={saving} onClick={() => act(null)}>
              Use workspace reviewers
            </button>
          )}
          {editing == null && (
            <button type="button" className="secondary" disabled={saving || profiles.length >= 8} onClick={() => setEditing(profiles.length)}>
              <Plus aria-hidden="true" /> Add reviewer
            </button>
          )}
        </div>
      </div>
      {profiles.map((p, index) => (
        <div className="settings-row" key={p.name}>
          <div>
            <strong>{p.name}</strong>
            <p>
              {[
                providerName([...data.providers,...(data.disabled_providers || [])], p.provider),
                p.model,
                p.effort,
                data.preferences.disabled_providers?.includes(p.provider) ? "Agent disabled" : p.automatic ? "Automatic" : "On request",
              ]
                .filter(Boolean)
                .join(" · ")}
            </p>
          </div>
          <div className="review-profile-actions">
            <button className="secondary" disabled={saving} onClick={() => setEditing(index)}>
              Edit
            </button>
            <button
              className="secondary"
              aria-label={"Remove " + p.name}
              disabled={saving}
              onClick={() => act(profiles.filter((_, i) => i !== index))}
            >
              Remove
            </button>
          </div>
        </div>
      ))}
      <div className="settings-row">
        <div>
          <strong>Send feedback to the original writer</strong>
          <p>When automatic reviewers request changes in a chat, let the writer revise the work and send it back for review. Each round uses additional agent turns.</p>
          {project && (project.review_loop == null ? <p>Using workspace feedback settings</p> :
            <button type="button" className="secondary" disabled={saving} onClick={() => saveLoop(null)}>
              Use workspace feedback settings
            </button>)}
        </div>
        <input type="checkbox" aria-label="Send feedback to the original writer"
          checked={loop?.enabled ?? false} disabled={saving}
          onChange={e => saveLoop({ enabled: e.target.checked, limit })}/>
      </div>
      {loop?.enabled && (
        <div className="settings-row">
          <div>
            <strong>Maximum review rounds</strong>
            <p>{limit === 1 ? "Report the first review without a revision." :
              "Includes the first review. Stops early when all reviewers request no further changes."}</p>
          </div>
          <select aria-label="Maximum review rounds" disabled={saving} value={limit}
            onChange={e => saveLoop({ enabled: true, limit: Number(e.target.value) })}>
            {Array.from({ length: 10 }, (_, i) => <option key={i} value={i + 1}>{i + 1}</option>)}
          </select>
        </div>
      )}
      {selected && editing != null && (
        <ProfileForm
          key={editing}
          profile={selected}
          providers={data.providers}
          saving={saving}
          existing={profiles.filter((_, i) => i !== editing).map((p) => p.name)}
          onCancel={() => setEditing(null)}
          onSave={(p) => {
            const changed = [...profiles];
            changed[editing] = p;
            act(changed);
          }}
        />
      )}
    </div>
  );
}
