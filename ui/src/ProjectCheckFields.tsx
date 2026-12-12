import { Field } from "./controls";
export interface CheckDraft {
  image: string;
  program: string;
  output: "text" | "image";
}
export function ProjectCheckFields({
  value,
  set,
}: {
  value: CheckDraft | null;
  set: (v: CheckDraft | null) => void;
}) {
  return (
    <>
      <label className="field">
        <span>
          <input
            type="checkbox"
            checked={!!value}
            onChange={(e) =>
              set(
                e.target.checked
                  ? {
                      image: "",
                      program: "",
                      output: "text",
                    }
                  : null,
              )
            }
          />{" "}
          Run my command on new PR revisions
        </span>
      </label>
      {!value && (
        <p className="meta">
          The reviewer reads the changes and the project’s test instructions, then
          chooses relevant checks. Reviews can run with Docker off. Enable this
          option to also run a specific command in your own Docker image.
        </p>
      )}
      {value && (
        <>
          <p className="meta">
            Starting this watch approves the command for future heads in this
            repository. It gets a temporary source snapshot in a local Linux
            container with networking disabled. Use an image you trust that
            contains your test dependencies, GNU timeout and env.
          </p>
          <Field label="Local Docker image ID">
            <input
              required
              pattern="sha256:[0-9a-f]{64}"
              placeholder="sha256:…"
              value={value.image}
              onChange={(e) => set({ ...value, image: e.target.value })}
            />
          </Field>
          <Field label="Command and arguments (one per line)">
            <textarea
              required
              rows={4}
              placeholder={"npm\ntest"}
              value={value.program}
              onChange={(e) => set({ ...value, program: e.target.value })}
            />
          </Field>
          <Field label="Command output">
            <select
              value={value.output}
              onChange={(e) =>
                set({
                  ...value,
                  output: e.target.value as CheckDraft["output"],
                })
              }
            >
              <option value="text">Test report (text)</option>
              <option value="image">
                Preview image on stdout (PNG, JPEG or WebP)
              </option>
            </select>
          </Field>
        </>
      )}
    </>
  );
}
