// A job may predate a model update. Keep the recorded fingerprint with its alias.
export function ocrLabel(id: string): string {
  const custom = /^X_([a-z][a-z0-9_]{0,15})_([a-f0-9]{12})$/.exec(id);
  return custom ? `${custom[1]} · ${custom[2]}` : id;
}
