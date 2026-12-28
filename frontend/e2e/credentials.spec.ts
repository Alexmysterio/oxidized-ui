import { expect, test, type Page } from "@playwright/test";

test.use({ locale: "es-ES" });

const session = {
  user: {
    id: 1,
    username: "admin",
    full_name: "Admin",
    email: null,
    avatar_url: null,
    role: "admin",
    language: "es",
    theme: "system",
    scope_groups: [],
  },
  csrf_token: "test-csrf",
  capabilities: [
    "nodes.read",
    "nodes.write",
    "backups.trigger",
    "versions.read",
    "config.read",
    "config.write",
    "config.apply",
    "groups.write",
    "logs.read",
    "jobs.read",
    "users.manage",
    "audit.read",
    "system.manage",
    "compliance.read",
    "compliance.write",
    "me.write",
  ],
};

const meta = {
  setup_required: false,
  oidc_enabled: false,
  available_languages: ["es", "en"],
  default_language: "es",
  app_version: "test",
  timezone: "Europe/Madrid",
  site_name: "Oxidized UI",
  logo_url: null,
};

const baseEffective = {
  input: { value: "ssh", source: "node", source_detail: null },
  port: { value: "22", source: "node", source_detail: null },
  username: { value: "netops", source: "node", source_detail: null },
  password: { set: false, source: "missing", source_detail: null },
  enable: { set: false, source: "missing", source_detail: null },
  output: { value: "git", source: "config", source_detail: "output.default" },
  timeout_seconds: { value: 20, source: "config", source_detail: "timeout" },
  prompt: { value: null, source: "model_or_config", source_detail: null },
};

function makeNode(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    name: "core-1",
    address: "10.0.0.1",
    model: "ios",
    group_name: "core",
    status: "ok",
    last_status_raw: "success",
    last_backup_at: new Date().toISOString(),
    last_failure_at: null,
    last_attempt_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    warnings: [],
    tags: {},
    maintenance: false,
    retry: null,
    config_state: null,
    facts: null,
    input: "ssh",
    port: 22,
    username: "netops",
    has_password: false,
    has_enable: false,
    vars: {},
    effective: baseEffective,
    ...overrides,
  };
}

const groupFixture = {
  name: "core",
  node_count: 1,
  username: "primary",
  has_password: true,
  credential_count: 2,
  credentials: [
    { id: "cred-1", name: "Principal", username: "primary", has_password: true },
    { id: "cred-2", name: "Respaldo", username: "backup", has_password: true },
  ],
  has_enable: false,
  vars: {},
  models: {
    ios: {
      username: "ios-primary",
      has_password: true,
      has_enable: false,
      credential_count: 2,
      credentials: [
        { id: "model-1", name: "IOS principal", username: "ios-primary", has_password: true },
        { id: "model-2", name: "IOS respaldo", username: "ios-backup", has_password: true },
      ],
      vars: {},
    },
  },
  state: "applied",
  draft: false,
};

async function mockApp(page: Page, options: { node: ReturnType<typeof makeNode>; onPatch?: (payload: Record<string, unknown>) => void }) {
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/api/meta")) return route.fulfill({ json: meta });
    if (path.endsWith("/api/auth/session")) return route.fulfill({ json: session });
    if (path.endsWith("/api/nodes/1") && request.method() === "PATCH") {
      options.onPatch?.(request.postDataJSON() as Record<string, unknown>);
      return route.fulfill({
        json: { node: options.node, reload_status: "ok", warnings: [] },
      });
    }
    if (path === "/api/nodes") {
      return route.fulfill({
        json: { items: [options.node], page: 1, page_size: 25, total: 1, total_pages: 1 },
      });
    }
    if (/\/api\/nodes\/1$/.test(path)) return route.fulfill({ json: options.node });
    if (path.endsWith("/api/nodes/1/status")) {
      return route.fulfill({
        json: {
          node_id: 1,
          status: "ok",
          last_status_raw: "success",
          last_started_at: new Date().toISOString(),
          last_finished_at: new Date().toISOString(),
          last_success_at: new Date().toISOString(),
          last_failure_at: null,
          observed_at: new Date().toISOString(),
          active_job_id: null,
          stale: false,
        },
      });
    }
    if (path.endsWith("/api/nodes/1/versions")) {
      return route.fulfill({ json: { available: true, reason: null, versions: [] } });
    }
    if (path.endsWith("/api/nodes/1/config")) {
      return route.fulfill({ body: "hostname core-1\n", contentType: "text/plain" });
    }
    if (path.endsWith("/api/nodes/1/history")) {
      return route.fulfill({ json: { node_id: 1, total: 0, success_rate: null, items: [] } });
    }
    if (path.endsWith("/api/groups")) {
      return route.fulfill({
        json: {
          groups: [
            {
              ...groupFixture,
              has_password: true,
              has_enable: true,
              models: {},
            },
          ],
          requires_admin_apply: false,
          draft_revision_id: null,
        },
      });
    }
    if (path.endsWith("/api/config/catalog")) {
      return route.fulfill({
        json: {
          models: ["ios"],
          model_vendors: { ios: "cisco" },
          inputs: ["ssh", "telnet"],
          outputs: ["git"],
          vars: [],
          prompts: [],
        },
      });
    }
    if (path.endsWith("/api/nodes/tags")) return route.fulfill({ json: { items: [] } });
    if (path.endsWith("/api/preferences")) return route.fulfill({ json: { favorites: [], saved_filters: [] } });
    if (path.endsWith("/api/status")) {
      return route.fulfill({
        json: {
          oxidized: {
            state: "online",
            api_online: true,
            container_state: "running",
            container_running: true,
            health: "healthy",
            last_seen_at: null,
            version: null,
          },
          nodes: { total: 1, ok: 1, failed: 0, pending: 0, never: 0 },
          backups: { last_success_at: null, last_failure_at: null, active_jobs: 0 },
          activity: [],
          sla: { days: 14, groups: [] },
          warnings: [],
        },
      });
    }
    if (path.endsWith("/api/jobs")) {
      return route.fulfill({ json: { items: [], page: 1, page_size: 25, total: 0, total_pages: 1 } });
    }
    return route.fulfill({ json: {} });
  });
}

test("node edit shows password and enable inputs for inherited secrets", async ({ page }) => {
  let payload: Record<string, unknown> | null = null;
  const node = makeNode({
    effective: {
      ...baseEffective,
      password: { set: true, source: "group", source_detail: "core" },
      enable: { set: true, source: "group", source_detail: "core" },
    },
  });
  await mockApp(page, { node, onPatch: (value) => (payload = value) });

  await page.goto("/nodes/1");
  await page.getByRole("button", { name: "Editar nodo" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("Contraseña heredada de Grupo");
  await expect(dialog).toContainText("Contraseña de enable heredada de Grupo");

  const passwordInput = dialog.locator('input[aria-label="Contraseña"]');
  const enableInput = dialog.locator('input[aria-label="Enable"]');
  await expect(passwordInput).toBeVisible();
  await expect(enableInput).toBeVisible();

  await passwordInput.fill("NodePassword9!");
  await enableInput.fill("NodeEnable9!");
  await dialog.getByRole("button", { name: "Guardar cambios" }).click();

  await expect(dialog).toHaveCount(0);
  expect(payload).toMatchObject({
    password: "NodePassword9!",
    enable: "NodeEnable9!",
    clear_password: false,
    clear_enable: false,
  });
});

test("node edit shows password and enable inputs when no secret is configured", async ({ page }) => {
  let payload: Record<string, unknown> | null = null;
  const node = makeNode({
    group_name: null,
    effective: baseEffective,
  });
  await mockApp(page, { node, onPatch: (value) => (payload = value) });

  await page.goto("/nodes/1");
  await page.getByRole("button", { name: "Editar nodo" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();

  const passwordInput = dialog.locator('input[aria-label="Contraseña"]');
  const enableInput = dialog.locator('input[aria-label="Enable"]');
  await expect(passwordInput).toBeVisible();
  await expect(enableInput).toBeVisible();

  await passwordInput.fill("FreshPassword9!");
  await dialog.getByRole("button", { name: "Guardar cambios" }).click();

  await expect(dialog).toHaveCount(0);
  expect(payload).toMatchObject({ password: "FreshPassword9!", clear_password: false });
  expect(payload).not.toHaveProperty("enable");
});

test("node edit keeps keep/replace/clear controls for own secrets", async ({ page }) => {
  let payload: Record<string, unknown> | null = null;
  const node = makeNode({
    has_password: true,
    has_enable: true,
    effective: {
      ...baseEffective,
      password: { set: true, source: "node", source_detail: null },
      enable: { set: true, source: "node", source_detail: null },
    },
  });
  await mockApp(page, { node, onPatch: (value) => (payload = value) });

  await page.goto("/nodes/1");
  await page.getByRole("button", { name: "Editar nodo" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  const passwordInput = dialog.locator('input[aria-label="Contraseña"]');
  const enableInput = dialog.locator('input[aria-label="Enable"]');
  await expect(passwordInput).toHaveCount(0);
  await expect(enableInput).toHaveCount(0);

  await dialog.getByRole("combobox", { name: "Contraseña", exact: true }).click();
  await page.getByRole("option", { name: "Reemplazar contraseña" }).click();
  await expect(passwordInput).toBeVisible();

  await dialog.getByRole("combobox", { name: "Enable", exact: true }).click();
  await page.getByRole("option", { name: "Reemplazar enable" }).click();
  await expect(enableInput).toBeVisible();

  await passwordInput.fill("OwnPassword9!");
  await enableInput.fill("OwnEnable9!");
  await dialog.getByRole("button", { name: "Guardar cambios" }).click();

  await expect(dialog).toHaveCount(0);
  expect(payload).toMatchObject({
    password: "OwnPassword9!",
    enable: "OwnEnable9!",
    clear_password: false,
    clear_enable: false,
  });
});

test("group edit reorders and submits multiple credentials per group and model", async ({ page }) => {
  let payload: Record<string, unknown> | null = null;
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/api/meta")) return route.fulfill({ json: meta });
    if (path.endsWith("/api/auth/session")) return route.fulfill({ json: session });
    if (path === "/api/groups/core" && request.method() === "PATCH") {
      payload = request.postDataJSON() as Record<string, unknown>;
      return route.fulfill({
        json: {
          revision_id: 2,
          requires_admin_apply: true,
          group: { ...groupFixture, has_enable: true },
        },
      });
    }
    if (path.endsWith("/api/groups")) {
      return route.fulfill({
        json: { groups: [groupFixture], requires_admin_apply: false, draft_revision_id: null },
      });
    }
    if (path.endsWith("/api/config/catalog")) {
      return route.fulfill({
        json: {
          models: ["ios"],
          model_vendors: { ios: "cisco" },
          inputs: ["ssh"],
          outputs: ["git"],
          vars: [],
          prompts: [],
        },
      });
    }
    if (path.endsWith("/api/preferences")) return route.fulfill({ json: { favorites: [], saved_filters: [] } });
    return route.fulfill({ json: {} });
  });

  await page.goto("/groups");
  await page.getByRole("button", { name: /^core/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();

  const groupCredentials = dialog.getByRole("group", { name: "Credenciales compartidas" });
  const overrideCredentials = dialog.getByRole("group", { name: "Credenciales por modelo 1" });
  await expect(groupCredentials.getByLabel("Nombre / comentario 1", { exact: true })).toHaveValue("Principal");
  await expect(groupCredentials.getByLabel("Usuario 1", { exact: true })).toHaveValue("primary");
  await expect(groupCredentials.getByLabel("Usuario 2", { exact: true })).toHaveValue("backup");
  await expect(groupCredentials.getByLabel("Contraseña 1", { exact: true })).toHaveAttribute(
    "placeholder",
    "Dejar vacío para mantener la actual",
  );
  await expect(overrideCredentials.getByLabel("Usuario 1", { exact: true })).toHaveValue("ios-primary");
  await expect(overrideCredentials.getByLabel("Usuario 2", { exact: true })).toHaveValue("ios-backup");

  await groupCredentials.getByRole("button", { name: "Bajar credencial" }).first().click();
  await expect(groupCredentials.getByLabel("Nombre / comentario 1", { exact: true })).toHaveValue("Respaldo");
  await expect(groupCredentials.getByLabel("Usuario 1", { exact: true })).toHaveValue("backup");
  await expect(groupCredentials.getByLabel("Usuario 2", { exact: true })).toHaveValue("primary");

  await overrideCredentials.getByRole("button", { name: "Subir credencial" }).last().click();
  await expect(overrideCredentials.getByLabel("Usuario 1", { exact: true })).toHaveValue("ios-backup");
  await expect(overrideCredentials.getByLabel("Usuario 2", { exact: true })).toHaveValue("ios-primary");

  await groupCredentials.getByLabel("Contraseña 2", { exact: true }).fill("NewPrimaryPass9!");
  await groupCredentials.getByRole("button", { name: "Añadir usuario/contraseña" }).click();
  await groupCredentials.getByLabel("Nombre / comentario 3", { exact: true }).fill("Tercera");
  await groupCredentials.getByLabel("Usuario 3", { exact: true }).fill("third");
  await groupCredentials.getByLabel("Contraseña 3", { exact: true }).fill("ThirdPassword9!");

  const enableInputs = dialog.locator('input[aria-label="Enable compartido"]');
  await expect(enableInputs).toHaveCount(2);
  await enableInputs.first().fill("GroupEnable9!");
  await enableInputs.last().fill("OverrideEnable9!");
  await dialog.getByRole("button", { name: "Guardar borrador" }).click();

  await expect(dialog).toHaveCount(0);
  expect(payload).toMatchObject({
    credentials: [
      { id: "cred-2", name: "Respaldo", username: "backup" },
      { id: "cred-1", name: "Principal", username: "primary", password: "NewPrimaryPass9!" },
      { name: "Tercera", username: "third", password: "ThirdPassword9!" },
    ],
    enable: "GroupEnable9!",
    clear_enable: false,
    models: {
      ios: {
        credentials: [
          { id: "model-2", name: "IOS respaldo", username: "ios-backup" },
          { id: "model-1", name: "IOS principal", username: "ios-primary" },
        ],
        enable: "OverrideEnable9!",
        clear_enable: false,
      },
    },
  });
  expect(payload).not.toHaveProperty("password");
  expect(payload).not.toHaveProperty("clear_password");
});
