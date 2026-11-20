import { AlertTriangle, Check, CheckCircle2, Copy, Download, ExternalLink, RefreshCw, Sparkles } from "lucide-react";
import React, { useEffect, useState } from "react";
import { copyToClipboard } from "../lib/clipboard";
import { UpdateInfo } from "../types";
import { Button } from "./ui";

interface UpdatePanelProps {
  currentVersion: string;
  status: UpdateInfo | null;
  onCheckNow: () => Promise<void>;
  autoCheckEnabled: boolean;
}

const DOCKER_UPDATE_COMMANDS = "docker compose pull\ndocker compose up -d";
const SOURCE_UPDATE_DOCS_URL =
  "https://github.com/ots-downloader/onthespot/blob/fastapi-dev/docs/INSTALLATION.md#updating";

export const UpdatePanel: React.FC<UpdatePanelProps> = ({ currentVersion, status, onCheckNow, autoCheckEnabled }) => {
  const [checking, setChecking] = useState(false);
  const [requestError, setRequestError] = useState("");
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  useEffect(() => {
    if (copyState === "idle") return;
    const timer = window.setTimeout(() => setCopyState("idle"), 2000);
    return () => window.clearTimeout(timer);
  }, [copyState]);

  // "Checked less than a minute ago" stops being true after a minute, so the
  // line goes away then. The server's floor is 60 seconds.
  const [reusedNoteShown, setReusedNoteShown] = useState(false);
  useEffect(() => {
    setReusedNoteShown(Boolean(status?.reused_recent_check));
    if (!status?.reused_recent_check) return;
    const timer = window.setTimeout(() => setReusedNoteShown(false), 60_000);
    return () => window.clearTimeout(timer);
  }, [status]);

  const checkNow = async () => {
    setChecking(true);
    setRequestError("");
    try {
      await onCheckNow();
    } catch {
      setRequestError("Could not reach the OnTheSpot server to check for updates.");
    } finally {
      setChecking(false);
    }
  };

  const copyCommands = async () => {
    setCopyState((await copyToClipboard(DOCKER_UPDATE_COMMANDS)) ? "copied" : "failed");
  };

  const error = requestError || status?.error || "";
  // The background checker retries a failed check after an hour, but only when
  // automatic checks are on and the build is not a development build.
  const willRetry = !requestError && Boolean(status?.error) && autoCheckEnabled && !status?.development_build;
  const checkedAt = status?.checked_at ? new Date(status.checked_at * 1000).toLocaleString() : "";

  return (
    <section className="mt-6 rounded-xl border border-line bg-surface p-5 shadow-xs">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-start">
        <div>
          <p className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-accent">
            <Sparkles className="h-3.5 w-3.5" /> Application Release & Updates
          </p>
          <h3 className="mt-1.5 text-base font-bold text-fg">
            Keep OnTheSpot Current
          </h3>
          <p className="mt-1 text-xs text-fg-muted">
            Running version <span className="font-mono font-medium text-fg">{currentVersion || "unknown"}</span>.{" "}
            {autoCheckEnabled
              ? "The server checks GitHub for a new release at startup and once a day."
              : "Automatic checks are off in Settings. Check Now still works."}
          </p>
        </div>
        <Button
          id="btn-check-updates-now"
          variant="secondary"
          size="sm"
          label={checking ? "Checking…" : "Check Now"}
          icon={<RefreshCw className={`h-3.5 w-3.5 ${checking ? "animate-spin" : ""}`} />}
          onClick={() => void checkNow()}
          isDisabled={checking}
        />
      </div>

      <div className="mt-4 border-t border-line pt-4 space-y-3">
        {reusedNoteShown && !requestError && (
          <p className="text-xs text-fg-muted">
            Checked less than a minute ago. Showing that result.
          </p>
        )}

        {error && (
          <p className="flex items-center gap-2 text-xs text-warning-fg">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>
              {error}
              {willRetry ? " The server tries again in about an hour." : ""}
            </span>
          </p>
        )}

        {status?.development_build ? (
          <p className="text-xs text-fg-muted">
            Development build: no update prompts.
            {status.latest_version ? ` The latest release is ${status.latest_version}.` : ""}
          </p>
        ) : status?.update_available ? (
          <div className="rounded-lg bg-accent-subtle border border-accent/40 p-3">
            <p className="flex items-center gap-1.5 text-xs font-bold text-accent">
              <Download className="h-4 w-4" />
              New Version Available: {status.latest_version}
            </p>
            <p className="mt-2 text-[11px] text-fg-muted">
              To update a Docker install, run these commands in the folder that holds your <span className="font-mono">compose.yml</span>:
            </p>
            <code className="mt-1 block overflow-x-auto whitespace-pre rounded-md bg-console p-2 font-mono text-[11px] text-console-fg">
              {DOCKER_UPDATE_COMMANDS}
            </code>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <Button
                id="btn-copy-update-commands"
                variant="secondary"
                size="sm"
                label={copyState === "copied" ? "Copied" : copyState === "failed" ? "Copy failed, select the text" : "Copy commands"}
                icon={copyState === "copied" ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
                onClick={() => void copyCommands()}
              />
              {status.release_url && (
                <a
                  href={status.release_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-line-strong bg-surface text-fg text-xs font-medium hover:bg-raised transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <ExternalLink className="w-3 h-3" /> Release notes
                </a>
              )}
            </div>
            <p className="mt-2 text-[11px] text-fg-muted">
              Built from source? Follow{" "}
              <a
                href={SOURCE_UPDATE_DOCS_URL}
                target="_blank"
                rel="noopener noreferrer"
                className="font-medium text-accent underline"
              >
                Updating in the install guide
              </a>
              .
            </p>
          </div>
        ) : !status?.checked_at ? (
          <p className="text-xs text-fg-muted">
            Not checked yet. Press Check Now to ask GitHub for the latest release.
          </p>
        ) : !error ? (
          <p className="flex items-center gap-2 text-xs text-fg-muted">
            <CheckCircle2 className="h-4 w-4 text-success-fg" />
            <span>You are on the latest release of OnTheSpot.</span>
          </p>
        ) : null}

        {checkedAt && (
          <p className="text-[10px] text-fg-subtle">
            Last checked {checkedAt} · Repository: {status?.repository || "ots-downloader/onthespot"}
          </p>
        )}
      </div>
    </section>
  );
};
