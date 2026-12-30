import { useState } from "react";
import { Empty } from "../components/common";
import { useI18n } from "../i18n";
import type { MessageKey } from "../i18n/messages";
import { useStudio } from "../i18n/useStudio";
import { useSession } from "../session";
import { MemoryGovernance, SkillGovernance } from "./AdminGovernance";
import { WorkspaceAccess, WorkspaceAudit, WorkspacePolicy } from "./AdminWorkspace";
import CaseManager from "./CaseManager";
import "../styles/studio.css";
type Section = "members" | "keys" | "policy" | "memory" | "skills" | "cases" | "audit";
const SECTIONS: {
    id: Section;
    key: MessageKey;
    perm: string;
}[] = [
    { id: "members", key: "admin.members", perm: "workspaces:admin" },
    { id: "keys", key: "admin.keys", perm: "keys:manage" },
    { id: "policy", key: "admin.policy", perm: "workspaces:read" },
    { id: "memory", key: "admin.memory", perm: "memory:read" },
    { id: "skills", key: "admin.skills", perm: "skills:read" },
    { id: "audit", key: "admin.audit", perm: "workspaces:admin" },
];
export default function Admin() {
    const { t } = useI18n();
    const st = useStudio();
    const { me, can } = useSession();
    const visible = SECTIONS.filter(s => can(s.perm));
    const [section, setSection] = useState<Section>(visible[0]?.id ?? (can("cases:read") ? "cases" : "skills"));
    const permitted = section === "cases" ? can("cases:read") : visible.some(s => s.id === section);
    return <><div className="studio-header"><h1>{t("admin.title")}</h1><span className="studio-badge mono">{me?.workspace_id}</span></div><p className="studio-intro">{st("studio.release")}</p>
    <div className="tabs" role="tablist" style={{ marginBottom: 12 }}>{visible.map(s => <button key={s.id} id={`admin-tab-${s.id}`} type="button" role="tab" aria-selected={section === s.id} aria-controls="admin-panel" onClick={() => setSection(s.id)}>{t(s.key)}</button>)}{can("cases:read") ? <button id="admin-tab-cases" type="button" role="tab" aria-selected={section === "cases"} aria-controls="admin-panel" onClick={() => setSection("cases")}>{st("studio.cases")}</button> : null}</div>
    <section id="admin-panel" className="panel" role="tabpanel" aria-labelledby={`admin-tab-${section}`}>
      {!permitted ? <Empty>{st("studio.noPermission")}</Empty> : section === "cases" ? <CaseManager /> : section === "skills" ? <SkillGovernance /> : section === "memory" ? <MemoryGovernance /> : section === "members" || section === "keys" ? <WorkspaceAccess key={section} kind={section}/> : section === "policy" ? <WorkspacePolicy /> : <WorkspaceAudit />}
    </section></>;
}
