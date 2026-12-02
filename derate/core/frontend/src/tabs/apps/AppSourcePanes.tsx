const EXAMPLE = `schema: 1
id: my-app
title: My App
image: ghcr.io/me/app:1.0.0
ui: { port: 3000 }
env:
  OPENAI_API_BASE_URL: "{{base_url}}"
  OPENAI_API_KEY: "{{api_key}}"`

/** The definition as YAML: pasted, or filled in by an import or a Validate. */
export function PastePane({ yaml, onChange }: { yaml: string; onChange(text: string): void }) {
  return (
    <div className="fld">
      <label htmlFor="appdef-yaml">app.yaml</label>
      <textarea
        id="appdef-yaml"
        className="apptext"
        rows={18}
        value={yaml}
        spellCheck={false}
        placeholder={EXAMPLE}
        onChange={(e) => onChange(e.target.value)}
      />
    </div>
  )
}

/** A link the coordinator fetches. Nothing is fetched from the browser. */
export function ImportPane({ url, onChange }: { url: string; onChange(text: string): void }) {
  return (
    <div className="fld">
      <label htmlFor="appdef-url">Link to an app.yaml</label>
      <input
        id="appdef-url"
        className="mono"
        value={url}
        spellCheck={false}
        placeholder="https://github.com/owner/repo/blob/main/apps/my-app/app.yaml"
        onChange={(e) => onChange(e.target.value)}
      />
      <div className="unit">
        The coordinator fetches it over https and checks it; nothing is saved until you press Save. A GitHub page link
        works as-is.
      </div>
    </div>
  )
}
