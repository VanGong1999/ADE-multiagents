import { expect, test } from "@playwright/test";
import { api, login, state, uploadJob, waitJob } from "./helpers";
test("nested schema editor preserves array fields through save and reload", async ({ page }) => {
    const s = state();
    const name = `studio_${Date.now()}`;
    const schema = await api<{
        id: string;
    }>(s.keys.operator, "POST", "/api/v1/schemas", { name, template: "vat_invoice" });
    await login(page, s.keys.operator);
    await page.goto(`${s.base}/app/#/schemas`);
    await page.getByRole("button", { name, exact: true }).click();
    await page.getByRole("tab", { name: "Field tree", exact: true }).click();
    const row = page.locator('[data-schema-path="line_items[].quantity"]');
    await row.getByRole("button", { name: "Edit field" }).click();
    await page.getByLabel("Description", { exact: true }).fill("Quantity from the source row");
    const aliases = page.getByLabel("Aliases (comma separated)", { exact: true });
    await aliases.fill("");
    await aliases.pressSequentially("quantity, count");
    await expect(page.getByRole("button", {name:"Save draft",exact:true})).toBeDisabled();
    await page.getByRole("button", { name: "Apply field", exact: true }).click();
    await page.getByRole("button", { name: "Save draft", exact: true }).click();
    await expect(page.getByText("Saved", { exact: true })).toBeVisible();
    const saved = await api<{
        document: {
            properties: {
                line_items: {
                    items: {
                        properties: {
                            quantity: {
                                description: string;
                                "x-omniocr": {
                                    aliases: string[];
                                };
                            };
                        };
                    };
                };
            };
        };
    }>(s.keys.operator, "GET", `/api/v1/schemas/${schema.id}`);
    expect(saved.document.properties.line_items.items.properties.quantity.description).toBe("Quantity from the source row");
    expect(saved.document.properties.line_items.items.properties.quantity["x-omniocr"].aliases).toEqual(["quantity", "count"]);
    await page.reload();
    await page.locator("#api-key").fill(s.keys.operator);
    await page.locator("form button[type=submit]").click();
    await page.goto(`${s.base}/app/#/schemas`);
    await page.getByRole("button", { name, exact: true }).click();
    await page.getByRole("tab", { name: "Field tree", exact: true }).click();
    await expect(page.locator('[data-schema-path="line_items[].quantity"]')).toBeVisible();
});
test("case manager shows retention, non-reusability and scoped case history", async ({ page }) => {
    const s = state();
    const item = await api<{
        id: string;
    }>(s.keys.operator, "POST", "/api/v1/cases", {
        task_bucket: "INVOICE", source_kind: "rule_diagnosis", source_group: "studio-synthetic", symptom: "ROW_ROLE_CONFLICT",
        expected_behavior: "Keep amount assigned to the source row",
    });
    await login(page, s.keys.operator);
    await page.goto(`${s.base}/app/#/admin`);
    await page.getByRole("tab", { name: "Cases", exact: true }).click();
    await page.getByRole("button", { name: item.id, exact: true }).click();
    await expect(page.getByText("Not reusable", { exact: true })).toBeVisible();
    await expect(page.getByText(/days remaining/)).toBeVisible();
    await expect(page.getByRole("table", { name: "Case history" })).toContainText("collected");
});
test("relation selection navigates between source and relation table on one pinned revision", async ({ page }) => {
    const s = state();
    const job = await uploadJob(s.keys.operator, s.files.contract);
    expect(await waitJob(s.keys.operator, job)).toBe("succeeded");
    const result = await api<{
        document_id: string;
    }>(s.keys.operator, "GET", `/api/v1/jobs/${job}/result`);
    await login(page, s.keys.operator);
    await page.goto(`${s.base}/app/#/graph/${result.document_id}`);
    const download=page.waitForEvent("download");
    await page.getByRole("button",{name:"Export GraphML"}).click();
    expect((await download).suggestedFilename()).toMatch(/-g[0-9]+\.graph\.graphml$/);
    await page.getByRole("button", { name: "Inspect relation" }).first().click();
    await expect(page.locator(".studio-source img")).toBeVisible();
    await expect(page.getByRole("region", { name: "Relation evidence" })).toBeVisible();
    await expect(page.locator("tr[aria-selected=true]")).toHaveCount(1);
    await page.locator(".studio-node-list button").first().click();
    await expect(page.locator(".studio-graph [data-node][aria-pressed=true]")).toHaveCount(1);
});
test("schema field ordering is keyboard operable and export keeps the current draft", async ({ page }) => {
    const s = state();
    const name = `ordering_${Date.now()}`;
    await api(s.keys.operator, "POST", "/api/v1/schemas", { name, template: "purchase_contract" });
    await login(page, s.keys.operator);
    await page.goto(`${s.base}/app/#/schemas`);
    await page.getByRole("button", { name, exact: true }).click();
    await page.getByRole("tab", { name: "Field tree", exact: true }).click();
    const amount = page.locator('[data-schema-path="amount"]');
    await amount.getByRole("button", { name: "Move field up", exact: true }).click();
    await page.getByRole("tab", { name: "JSON Schema", exact: true }).click();
    const doc = await page.locator("#sc-doc").inputValue();
    expect(Object.keys(JSON.parse(doc).properties).indexOf("amount")).toBeLessThan(Object.keys(JSON.parse(doc).properties).indexOf("party_b"));
    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Export schema", exact: true }).click();
    expect((await download).suggestedFilename()).toBe(`${name}-v1.json`);
});
test("workspace policy saves through its version contract", async ({ page }) => {
    const s = state();
    await login(page, s.keys.admin);
    await page.goto(`${s.base}/app/#/admin`);
    await page.getByRole("tab", { name: "Policy", exact: true }).click();
    const input = page.getByLabel("Concurrent active jobs", { exact: false });
    await expect(input).toBeVisible();
    const old = await input.inputValue();
    await input.fill(old === "1" ? "2" : "1");
    await page.getByRole("button", { name: "Save policy", exact: true }).click();
    await expect(page.getByText("Policy saved", { exact: true })).toBeVisible();
    const me = await api<{
        workspace_id: string;
    }>(s.keys.admin, "GET", "/api/v1/me");
    const saved = await api<{
        policy: {
            max_active_jobs: number;
        };
    }>(s.keys.admin, "GET", `/api/v1/workspaces/${me.workspace_id}/policy`);
    expect(saved.policy.max_active_jobs).toBe(old === "1" ? 2 : 1);
    await input.fill(old);
    await page.getByRole("button", { name: "Save policy", exact: true }).click();
    await expect(page.getByText("Policy saved", { exact: true })).toBeVisible();
});

test("table cells link original source, document grid and relation nodes", async ({ page }) => {
    const s = state();
    const job = await uploadJob(s.keys.operator, s.files.table);
    expect(await waitJob(s.keys.operator, job)).toBe("succeeded");
    const detail = await api<{document_id:string}>(s.keys.operator,"GET",`/api/v1/jobs/${job}`);
    const graph = await api<{graph:{nodes:{node_id:string;attrs:{atom_kind?:string}}[]}}>(s.keys.operator,"GET",`/api/v1/documents/${detail.document_id}/graph`);
    const table = graph.graph.nodes.find(node=>node.attrs.atom_kind==="table");
    expect(table).toBeTruthy();
    await login(page,s.keys.operator);
    await page.goto(`${s.base}/app/#/graph/${detail.document_id}`);
    await page.getByLabel("Section, entity or table",{exact:true}).selectOption(table!.node_id);
    const cell=page.locator("table.grid td button").first();
    await expect(cell).toContainText("Item");
    await cell.click();
    await expect(cell).toHaveAttribute("aria-pressed","true");
    const selected=page.locator(".studio-graph [data-node][aria-pressed=true]");
    await expect(selected).toHaveCount(1);
    await expect(page.locator(".studio-source polygon[data-evidence].selected")).toHaveCount(1);
    const source=page.locator(".studio-source polygon[data-source-atom].selected");
    await source.click({force:true});
    await expect(cell).toHaveAttribute("aria-pressed","true");
});
