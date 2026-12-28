import { ArrowDown, ArrowUp, Plus, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { PasswordInput } from "@/components/shared/password-input";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { GroupCredential, GroupCredentialInput } from "@/types/api";

export interface CredentialRow {
  key: string;
  id?: string;
  name: string;
  username: string;
  password: string;
  hasPassword: boolean;
}

let credentialKey = 0;

export function newCredentialRow(
  options: { id?: string; name?: string; username?: string; hasPassword?: boolean } = {},
): CredentialRow {
  credentialKey += 1;
  return {
    key: `credential-${credentialKey}`,
    id: options.id,
    name: options.name ?? "",
    username: options.username ?? "",
    password: "",
    hasPassword: Boolean(options.hasPassword),
  };
}

export function credentialRowsFromApi(
  credentials: GroupCredential[] | undefined,
  fallback?: { username?: string | null; has_password?: boolean },
): CredentialRow[] {
  if (credentials?.length) {
    return credentials.map((item) =>
      newCredentialRow({
        id: item.id,
        name: item.name ?? "",
        username: item.username,
        hasPassword: item.has_password,
      }),
    );
  }
  if (fallback && (fallback.username || fallback.has_password)) {
    return [
      newCredentialRow({
        id: "legacy",
        username: fallback.username ?? "",
        hasPassword: Boolean(fallback.has_password),
      }),
    ];
  }
  return [];
}

export function credentialsPayload(rows: CredentialRow[]): GroupCredentialInput[] | null {
  const result: GroupCredentialInput[] = [];
  for (const row of rows) {
    const username = row.username.trim();
    if (!row.id && !username && !row.password) continue;
    if (!username || (!row.password && !row.hasPassword)) return null;
    result.push({
      ...(row.id ? { id: row.id } : {}),
      name: row.name.trim() || null,
      username,
      ...(row.password ? { password: row.password } : {}),
    });
  }
  return result;
}

export function CredentialsEditor({
  rows,
  onChange,
  title,
  help,
  addLabel,
  emptyLabel,
  idPrefix,
  ariaLabel,
}: {
  rows: CredentialRow[];
  onChange: (rows: CredentialRow[]) => void;
  title?: string;
  help?: string;
  addLabel: string;
  emptyLabel: string;
  idPrefix: string;
  ariaLabel?: string;
}) {
  const { t } = useTranslation();

  const updateRow = (key: string, patch: Partial<CredentialRow>) => {
    onChange(rows.map((row) => (row.key === key ? { ...row, ...patch } : row)));
  };

  const moveRow = (from: number, to: number) => {
    if (to < 0 || to >= rows.length) return;
    const next = [...rows];
    const [item] = next.splice(from, 1);
    next.splice(to, 0, item);
    onChange(next);
  };

  return (
    <div className="space-y-3" role="group" aria-label={ariaLabel ?? title ?? addLabel}>
      {title ? (
        <div className="space-y-1">
          <h3 className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">{title}</h3>
          {help ? <p className="text-[11px] leading-relaxed text-muted-foreground">{help}</p> : null}
        </div>
      ) : null}
      {rows.length === 0 ? (
        <p className="rounded-md border border-dashed px-3 py-4 text-xs text-muted-foreground">{emptyLabel}</p>
      ) : (
        <div className="space-y-2">
          {rows.map((row, index) => {
            const nameId = `${idPrefix}-name-${row.key}`;
            const usernameId = `${idPrefix}-username-${row.key}`;
            const passwordId = `${idPrefix}-password-${row.key}`;
            return (
              <div key={row.key} className="rounded-md border bg-muted/15 p-3">
                <div className="mb-2 flex items-center justify-between gap-2">
                  <span className="font-mono text-[11px] text-muted-foreground">#{index + 1}</span>
                  <div className="flex items-center gap-1">
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      disabled={index === 0}
                      onClick={() => moveRow(index, index - 1)}
                      aria-label={t("groups.moveCredentialUp")}
                      title={t("groups.moveCredentialUp")}
                    >
                      <ArrowUp />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      disabled={index === rows.length - 1}
                      onClick={() => moveRow(index, index + 1)}
                      aria-label={t("groups.moveCredentialDown")}
                      title={t("groups.moveCredentialDown")}
                    >
                      <ArrowDown />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      onClick={() => onChange(rows.filter((item) => item.key !== row.key))}
                      aria-label={t("common.remove")}
                      title={t("common.remove")}
                    >
                      <X />
                    </Button>
                  </div>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-1 sm:col-span-2">
                    <Label htmlFor={nameId}>{t("groups.credentialName", { index: index + 1 })}</Label>
                    <Input
                      id={nameId}
                      value={row.name}
                      onChange={(event) => updateRow(row.key, { name: event.target.value })}
                      placeholder={t("groups.credentialNamePlaceholder")}
                      autoComplete="off"
                      className="h-8"
                    />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor={usernameId}>{t("groups.credentialUsername", { index: index + 1 })}</Label>
                    <Input
                      id={usernameId}
                      value={row.username}
                      onChange={(event) => updateRow(row.key, { username: event.target.value })}
                      autoComplete="off"
                      className="h-8"
                    />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor={passwordId}>{t("groups.credentialPassword", { index: index + 1 })}</Label>
                    <PasswordInput
                      id={passwordId}
                      value={row.password}
                      onChange={(event) => updateRow(row.key, { password: event.target.value })}
                      autoComplete="new-password"
                      placeholder={row.hasPassword ? t("groups.credentialKeepPlaceholder") : undefined}
                      className="h-8"
                    />
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
      <Button type="button" variant="outline" size="sm" onClick={() => onChange([...rows, newCredentialRow()])}>
        <Plus />
        {addLabel}
      </Button>
    </div>
  );
}
