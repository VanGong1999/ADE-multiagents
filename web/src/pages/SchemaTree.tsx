import { useEffect, useMemo, useState } from "react";
import { useStudio } from "../i18n/useStudio";
type Node = Record<string, unknown>;
interface Entry {
    node: Node;
    pointer: string[];
    parent: string[];
    name: string;
    path: string;
    depth: number;
    required: boolean;
}
const object = (v: unknown): Node => v !== null && typeof v === "object" && !Array.isArray(v) ? v as Node : {};
const base = (n: Node): Node => Array.isArray(n.anyOf) ? object(n.anyOf.find((x) => object(x).type !== "null")) : n;
const type = (n: Node): string => { const v = base(n).type; return String(Array.isArray(v) ? v.find((x) => x !== "null") : v ?? (n.$ref ? "$ref" : "unknown")); };
function tree(root: Node): Entry[] {
    const out: Entry[] = [];
    const walk = (node: Node, pointer: string[], path: string, depth: number) => {
        if (depth > 7)
            return;
        if (Array.isArray(node.anyOf)) {
            const index = node.anyOf.findIndex((x) => object(x).type !== "null");
            if (index >= 0)
                return walk(object(node.anyOf[index]), [...pointer, "anyOf", String(index)], path, depth);
        }
        if (type(node) === "array")
            return walk(object(node.items), [...pointer, "items"], `${path}[]`, depth);
        const props = object(node.properties);
        for (const [name, value] of Object.entries(props)) {
            const p = [...pointer, "properties", name];
            const fieldPath = path ? `${path}.${name}` : name;
            out.push({ node: object(value), pointer: p, parent: pointer, name, path: fieldPath, depth, required: Array.isArray(node.required) && node.required.includes(name) });
            walk(object(value), p, fieldPath, depth + 1);
        }
    };
    walk(root, [], "", 0);
    return out;
}
// JSON Pointer arrays must preserve nullable union entries, so traverse array containers without casting.
function mutableAt(root: Node, pointer: string[]): Node { let n: unknown = root; for (const key of pointer)
    n = (n as Record<string, unknown>)[key]; return n as Node; }
export default function SchemaTree({ document, disabled, onChange, onPendingChange }: {
    document: Node;
    disabled: boolean;
    onChange: (doc: Node) => void;
    onPendingChange: (pending:boolean)=>void;
}) {
    const st = useStudio();
    const entries = useMemo(() => tree(document), [document]);
    const [dragging, setDragging] = useState<string | null>(null);
    const [selected, setSelected] = useState<string | null>(null);
    const [name, setName] = useState("");
    const [definition, setDefinition] = useState("");
    const [aliasesText, setAliasesText] = useState("");
    const [required, setRequired] = useState(false);
    const [error, setError] = useState(false);
    const entry = entries.find((e) => e.path === selected);
    const pending=!!entry&&(name!==entry.name||definition!==JSON.stringify(entry.node,null,2)||required!==entry.required);
    useEffect(()=>onPendingChange(pending),[pending,onPendingChange]);
    let draft: Node = {};
    try {
        draft = object(JSON.parse(definition));
    }
    catch { /* keep raw invalid input editable */ }
    const pick = (e: Entry) => { if(pending&&!window.confirm(st("studio.discard")))return; setSelected(e.path); setName(e.name); setDefinition(JSON.stringify(e.node, null, 2)); setAliasesText(Array.isArray(object(e.node["x-omniocr"]).aliases) ? (object(e.node["x-omniocr"]).aliases as string[]).join(", ") : ""); setRequired(e.required); setError(false); };
    const patch = (key: string, value: unknown) => setDefinition(JSON.stringify({ ...draft, [key]: value }, null, 2));
    const semantic = (key: string, value: unknown) => patch("x-omniocr", { ...object(draft["x-omniocr"]), [key]: value });
    const setType = (next: string) => { const common = Object.fromEntries(Object.entries(draft).filter(([k]) => ["title", "description", "x-omniocr", "$comment"].includes(k))); setDefinition(JSON.stringify({ ...common, type: next, ...(next === "object" ? { additionalProperties: false, properties: {}, required: [] } : next === "array" ? { items: { type: "string" } } : {}) }, null, 2)); };
    const apply = () => {
        if (!entry || disabled)
            return;
        try {
            const node = JSON.parse(definition) as unknown;
            if (!node || typeof node !== "object" || Array.isArray(node) || !/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(name))
                throw Error();
            const copy = structuredClone(document);
            const parent = mutableAt(copy, entry.parent);
            const props = object(parent.properties);
            if (name !== entry.name && name in props)
                throw Error();
            parent.properties = Object.fromEntries(Object.entries(props).map(([key, value]) => key === entry.name ? [name, node] : [key, value]));
            parent.required = [...(Array.isArray(parent.required) ? parent.required.filter((key) => key !== entry.name) : []), ...(required ? [name] : [])];
            onChange(copy);
            setSelected(null);
            setError(false);
        }
        catch {
            setError(true);
        }
    };
    const add = (parentPointer: string[]) => {
        if(pending&&!window.confirm(st("studio.discard")))return;
        const copy = structuredClone(document);
        let parent = base(mutableAt(copy, parentPointer));
        if (type(parent) === "array") {
            parent.items ??= { type: "object", additionalProperties: false, properties: {}, required: [] };
            parent = base(object(parent.items));
        }
        if (type(parent) !== "object")
            return;
        const props = object(parent.properties);
        let n = 1;
        for (; n <= Object.keys(props).length + 1; n++) {
            if (!(`field_${n}` in props)) break;
        }
        parent.properties = { ...props, [`field_${n}`]: { type: "string" } };
        onChange(copy);
        setSelected(null);
    };
    const reorder = (source: Entry, target: Entry) => { if (disabled || JSON.stringify(source.parent) !== JSON.stringify(target.parent) || source.path === target.path)
        return; const copy = structuredClone(document); const parent = mutableAt(copy, source.parent); const pairs = Object.entries(object(parent.properties)); const from = pairs.findIndex(([key]) => key === source.name), to = pairs.findIndex(([key]) => key === target.name); const moved = pairs.splice(from, 1)[0]; if (!moved)
        return; pairs.splice(to, 0, moved); parent.properties = Object.fromEntries(pairs); onChange(copy); };
    const remove = () => { if (!entry || disabled)
        return; const copy = structuredClone(document); const parent = mutableAt(copy, entry.parent); const props = object(parent.properties); delete props[entry.name]; parent.properties = props; if (Array.isArray(parent.required))
        parent.required = parent.required.filter((n) => n !== entry.name); onChange(copy); setSelected(null); };
    return <div className="studio-editor"><div><div className="studio-tree" role="tree" aria-label={st("studio.tree")}>
    {entries.map((e) => <div key={e.path} role="treeitem" aria-level={e.depth + 1} aria-selected={e.path === selected} className="studio-tree-row" data-schema-path={e.path} draggable={!disabled} onDragStart={event => { setDragging(e.path); event.dataTransfer.effectAllowed = "move"; }} onDragOver={event => { if (dragging)
            event.preventDefault(); }} onDrop={event => { event.preventDefault(); const source = entries.find(n => n.path === dragging); if (source)
            reorder(source, e); setDragging(null); }} onDragEnd={() => setDragging(null)} style={{ paddingLeft: 10 + e.depth * 16 }}>
      {!disabled ? <><button type="button" className="link" aria-label={st("studio.moveUp")} disabled={!entries.some((other, index) => index < entries.indexOf(e) && JSON.stringify(other.parent) === JSON.stringify(e.parent))} onClick={() => { const siblings = entries.filter(other => JSON.stringify(other.parent) === JSON.stringify(e.parent)); const target = siblings[siblings.indexOf(e) - 1]; if (target)
            reorder(e, target); }}>↑</button><button type="button" className="link" aria-label={st("studio.moveDown")} disabled={!entries.some((other, index) => index > entries.indexOf(e) && JSON.stringify(other.parent) === JSON.stringify(e.parent))} onClick={() => { const siblings = entries.filter(other => JSON.stringify(other.parent) === JSON.stringify(e.parent)); const target = siblings[siblings.indexOf(e) + 1]; if (target)
            reorder(e, target); }}>↓</button></> : null}<span className="mono">{e.name}{e.required ? <span title={st("studio.required")} className="studio-warning"> *</span> : null}</span><span className="studio-type">{type(e.node)}</span>
      <button type="button" className="link" aria-label={st("studio.edit")} onClick={() => pick(e)}>{st("studio.edit")}</button>
      {!disabled && (type(e.node) === "object" || (type(e.node) === "array" && type(object(e.node.items)) === "object")) ? <button type="button" className="link" aria-label={`${st("studio.add")}: ${e.path}`} onClick={() => add(e.pointer)}>+</button> : null}
    </div>)}
  </div>{!disabled ? <div className="studio-actions"><button type="button" onClick={() => add([])}>{st("studio.add")}</button></div> : null}</div>
  {entry ? <section className="studio-form" aria-label={st("studio.edit")}><p className="mono meta">{entry.path}</p>
    <label htmlFor="field-name">{st("studio.fieldName")}</label><input id="field-name" value={name} onChange={e => setName(e.target.value)} disabled={disabled}/>
    <label htmlFor="field-type">{st("studio.type")}</label><select id="field-type" value={type(draft)} disabled={disabled || !!draft.$ref || Array.isArray(draft.anyOf)} onChange={e => setType(e.target.value)}>{["string", "number", "integer", "boolean", "object", "array", ...(draft.$ref ? ["$ref"] : [])].map(k => <option key={k} value={k}>{k}</option>)}</select>
    <label htmlFor="field-description">{st("studio.description")}</label><input id="field-description" value={typeof draft.description === "string" ? draft.description : ""} onChange={e => patch("description", e.target.value)} disabled={disabled}/>
    <div className="studio-checks"><label><input type="checkbox" checked={required} onChange={e => setRequired(e.target.checked)} disabled={disabled}/>{st("studio.required")}</label><label><input type="checkbox" checked={Array.isArray(draft.anyOf) || Array.isArray(draft.type) && draft.type.includes("null")} disabled={disabled || !!draft.$ref} onChange={e => { if (Array.isArray(draft.anyOf)) {
            setDefinition(JSON.stringify(base(draft), null, 2));
        }
        else
            patch("type", e.target.checked ? [type(draft), "null"] : type(draft)); }}/>{st("studio.nullable")}</label><label><input type="checkbox" checked={object(draft["x-omniocr"]).critical === true} disabled={disabled} onChange={e => semantic("critical", e.target.checked)}/>{st("studio.critical")}</label></div>
    <label htmlFor="field-aliases">{st("studio.aliases")}</label><input id="field-aliases" value={aliasesText} disabled={disabled} onChange={e => {setAliasesText(e.target.value);semantic("aliases", e.target.value.split(/[,，]/).map(x => x.trim()).filter(Boolean));}}/>
    <label htmlFor="field-normalizer">{st("studio.normalizer")}</label><select id="field-normalizer" value={String(object(draft["x-omniocr"]).normalizer ?? "none")} disabled={disabled} onChange={e => semantic("normalizer", e.target.value)}>{["none", "trim", "date_iso", "decimal", "upper", "identifier", "digits", "contract_code_v1"].map(k => <option key={k} value={k}>{k}</option>)}</select>
    {object(draft["x-omniocr"]).normalizer === "contract_code_v1" && <div className="meta">
      <p>{st("studio.contractCode")}</p>
      {typeof draft.pattern === "string" && <p className="studio-warning">{st("studio.contractPattern")} <code>{draft.pattern}</code>
        {!disabled && <button type="button" className="link" onClick={() => patch("pattern", undefined)}>{st("studio.clearPattern")}</button>}</p>}
    </div>}
    <div className="studio-detail-grid"><div><label htmlFor="field-unit">{st("studio.unit")}</label><input id="field-unit" value={String(object(draft["x-omniocr"]).unit ?? "")} disabled={disabled} onChange={e => semantic("unit", e.target.value || null)}/></div><div><label htmlFor="field-role">{st("studio.role")}</label><input id="field-role" value={String(object(draft["x-omniocr"]).role ?? "")} disabled={disabled} onChange={e => semantic("role", e.target.value || null)}/></div></div>
    <label htmlFor="field-definition">{st("studio.advanced")}</label><textarea id="field-definition" className="mono" value={definition} onChange={e => {setDefinition(e.target.value);try {const aliases=object(object(JSON.parse(e.target.value))["x-omniocr"]).aliases;setAliasesText(Array.isArray(aliases)?aliases.map(String).join(", "):"");}catch{/* retain the text buffer while JSON is incomplete */}}} readOnly={disabled} spellCheck={false} style={{ minHeight: 240 }}/>
    <p className="meta">{st("studio.inherited")}</p>{error ? <p role="alert" className="studio-warning">{st("studio.invalid")}</p> : null}
    {!disabled ? <div className="studio-actions"><button type="button" className="primary" onClick={apply}>{st("studio.apply")}</button><button type="button" className="danger" onClick={remove}>{st("studio.remove")}</button></div> : null}
  </section> : <div className="studio-form"><p className="meta">{st("studio.inherited")}</p><p className="mono">{entries.length} {st("studio.tree")}</p></div>}
  </div>;
}
