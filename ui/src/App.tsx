import {
  Activity,
  Bell,
  Disc3,
  Download,
  ListPlus,
  Sliders,
  Terminal,
  Users
} from "lucide-react";
import { useEffect, useLayoutEffect, useState } from "react";

import {
  activateProfile,
  addAccount,
  addToQueue,
  checkServerHealth,
  clearAllPending,
  clearCompletedDownloads,
  clearFailedDownloads,
  clearLogs,
  configureYouTubeAuthentication,
  DEFAULT_CONFIG,
  DEFAULT_PROFILES,
  deleteProfile,
  executeQueueAction,
  executeQueueBatchAction,
  fetchAccountHealth,
  fetchAccounts,
  fetchDownloadQueue,
  fetchLogs,
  fetchOTSConfig,
  fetchPendingQueue,
  fetchProfiles,
  fetchUpdateInfo,
  reconnectAccounts,
  removeAccount,
  removePendingItems,
  resetOTSConfig,
  retryFailedDownloads,
  saveOTSConfig,
  saveProfile,
  toggleQueuePause,
  updateOTSConfigValue,
  uploadYouTubeCookies
} from "./lib/api";
import { useNotifications } from "./lib/notifications";
import { applyAppearance } from "./lib/theme";
import {
  AccountHealth,
  AccountItem,
  DownloadProfile,
  DownloadQueueItem,
  IdentifyApplyResponse,
  LogEntry,
  OTSConfig,
  ParsingJob,
  PendingQueueItem,
  QueueBatchAction,
  SearchResultItem,
  UpdateInfo,
} from "./types";

import { AccountsManager } from "./components/AccountsManager";
import { DiagnosticsPanel } from "./components/DiagnosticsPanel";
import { DownloadQueue } from "./components/DownloadQueue";
import { IdentifyTrackModal } from "./components/IdentifyTrackModal";
import { LogViewer } from "./components/LogViewer";
import { NotificationBanner } from "./components/NotificationBanner";
import { NotificationHistory } from "./components/NotificationHistory";
import { ParsingPendingQueue } from "./components/ParsingPendingQueue";
import { SettingsPage } from "./components/SettingsPage";
import {
  AppShell,
  Badge,
  Button,
  SideNav,
  SideNavItem,
  SideNavSection,
  StatusDot,
  TopNav,
} from "./components/ui";

type NavigationTab = "parsing" | "queue" | "accounts" | "settings" | "diagnostics" | "logs";

export const uuid = Math.random().toString(36).substring(2, 7)

export default function App() {
  const [activeTab, setActiveTab] = useState<NavigationTab>("parsing");
  const [notificationHistoryOpen, setNotificationHistoryOpen] = useState(false);
  // Update status as last stored by the server. Reading it never calls GitHub.
  const [updateStatus, setUpdateStatus] = useState<UpdateInfo | null>(null);
  const [settingsFocusField, setSettingsFocusField] = useState<string | undefined>(undefined);

  // In-app links sent with backend notifications: "#settings/max_queue_size"
  // opens the settings page at that field, "#diagnostics" opens diagnostics.
  useEffect(() => {
    const openViewFromHash = () => {
      const hash = window.location.hash;
      const settingsMatch = hash.match(/^#settings(?:\/([\w-]+))?$/);
      if (settingsMatch) {
        setActiveTab("settings");
        setSettingsFocusField(settingsMatch[1]);
      } else if (hash === "#diagnostics") {
        setActiveTab("diagnostics");
      } else {
        return;
      }
      // Clear the hash so the same link works again on the next click.
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    };
    openViewFromHash();
    window.addEventListener("hashchange", openViewFromHash);
    return () => window.removeEventListener("hashchange", openViewFromHash);
  }, []);

  // Real-time Notification Banner & History Hook
  const {
    notifications,
    history,
    addNotification,
    dismissNotification,
    clearHistory,
  } = useNotifications(`ots-user-${uuid}`);

  // App Data States
  const [config, setConfig] = useState<OTSConfig>(DEFAULT_CONFIG);
  const [queue, setQueue] = useState<DownloadQueueItem[]>([]);
  const [identifyItem, setIdentifyItem] = useState<DownloadQueueItem | null>(null);
  const [parsingJobs, setParsingJobs] = useState<ParsingJob[]>([]);
  const [pendingQueue, setPendingQueue] = useState<PendingQueueItem[]>([]);
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [accountHealth, setAccountHealth] = useState<AccountHealth | null>(null);
  const [profiles, setProfiles] = useState<DownloadProfile[]>(DEFAULT_PROFILES);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [searchResults, setSearchResults] = useState<SearchResultItem[]>([]);
  const [isSearching, setIsSearching] = useState(false);
  const [downloadsPaused, setDownloadsPaused] = useState(false);
  const [serverStatus, setServerStatus] = useState<"online" | "offline">("online");
  const [serverVersion, setServerVersion] = useState("");

  // Light/dark mode follows the "Theme Appearance" setting. Runs before paint.
  useLayoutEffect(() => {
    applyAppearance(config.theme);
  }, [config.theme]);

  // Load initial data
  useEffect(() => {
    async function loadData() {
      try {
        const [
          health,
          cfg,
          q,
          pQueue,
          accs,
          profs,
          lgs,
          acctHealth,
          updates,
        ] = await Promise.all([
          checkServerHealth().catch(() => ({ status: "offline" as const, version: "", target: "" })),
          fetchOTSConfig().catch(() => DEFAULT_CONFIG),
          fetchDownloadQueue().catch(() => null),
          fetchPendingQueue().catch(() => null),
          fetchAccounts().catch(() => []),
          fetchProfiles().catch(() => DEFAULT_PROFILES),
          fetchLogs().catch(() => []),
          fetchAccountHealth().catch(() => null),
          fetchUpdateInfo().catch(() => null),
        ]);

        setServerStatus(health.status);
        setServerVersion(health.version);
        setConfig(cfg);
        if (q) setQueue(q);
        if (pQueue) setPendingQueue(pQueue);
        setAccounts(accs);
        setAccountHealth(acctHealth);
        setProfiles(profs);
        setLogs(lgs);
        setUpdateStatus(updates);
      } catch (err) {
        console.error("Initialization error", err);
      }
    }

    loadData();
  }, []);

  // Re-read the stored update status each time Diagnostics opens, so a page
  // left open picks up the daily background check. A failed read keeps the
  // old status.
  useEffect(() => {
    if (activeTab !== "diagnostics") return;
    fetchUpdateInfo()
      .then(setUpdateStatus)
      .catch(() => {});
  }, [activeTab]);

  useEffect(() => {
    async function refreshQueue() {
      try {
        const [
          q,
          pQueue,
        ] = await Promise.all([
          fetchDownloadQueue().catch((err) => {
            console.error("Could not refresh download queue", err);
            return null;
          }),
          fetchPendingQueue().catch((err) => {
            console.error("Could not refresh staged list", err);
            return null;
          }),
        ]);
        // A failed fetch keeps the list that is on screen
        if (q) setQueue(q);
        if (pQueue) setPendingQueue(pQueue);
      } catch (err) {
        console.error("Initialization error", err);
      }
    }

    refreshQueue();
  }, [notifications]);

  // Parsing & Pending Action Handlers
  const handleParseUrl = async (url: string, profileId?: string, autoQueue?: boolean) => {
    try {
      await addToQueue(url);
    } catch (err) {
      addNotification({
        title: `Url: ${url}`,
        message: err instanceof Error ? err.message : "Could not add URL",
        status: "error",
      });
      return false;
    }
    addNotification({
      title: `Url: ${url}`,
      message: `Added to Parsing Queue`,
    });
    return true;
  };

  const handleCancelJob = async (jobId: string) => {
    return
  };

  const handleDeleteJob = async (jobId: string) => {
    return
  };

  const handleClearCompletedJobs = async () => {
    return
  };

  const handleQueuePendingItems = async (itemIds: string[], profileId?: string) => {
    const [pending, updatedQueue] = await Promise.all([
      fetchPendingQueue(),
      fetchDownloadQueue(),
    ]);
    

    if (updatedQueue != queue) {
      addNotification({
        title: `Queued ${updatedQueue.length} track(s)`,
        message: `Transferred ${updatedQueue.length} parsed track(s) to the download queue.`,
        status: "Downloading",
        thumbnail: updatedQueue[0].thumbnail,
      });
    }
    setPendingQueue(pending);
    setQueue(updatedQueue);
  };

  const handleRemovePendingItems = async (itemIds: string[]): Promise<boolean> => {
    let removed = false;
    try {
      removed = await removePendingItems(itemIds);
    } catch (err) {
      console.error("Could not remove staged tracks", err);
    }
    if (!removed) {
      addNotification({
        title: "Could not remove tracks",
        message: "The tracks were not removed from the staged list. Try again.",
        status: "error",
      });
    }
    // Refetch after a failure too, so the list matches the server
    try {
      const pending = await fetchPendingQueue();
      setPendingQueue(pending);
    } catch (err) {
      console.error("Could not refresh staged list", err);
      if (removed) {
        addNotification({
          title: "Could not refresh staged list",
          message: "The tracks were removed, but the list could not be reloaded.",
          status: "error",
        });
      }
    }
    return removed;
  };

  const handleClearAllPending = async () => {
    try {
      await clearAllPending();
    } catch (err) {
      console.error("Could not clear staged list", err);
      addNotification({
        title: "Could not clear staged list",
        message: "The staged list was not cleared. Try again.",
        status: "error",
      });
      return;
    }
    setPendingQueue([]);
  };

  const handleRefreshParsingQueue = async () => {
    const [pending] = await Promise.all([
      fetchPendingQueue(),
    ]);
    setPendingQueue(pending);
  };

  // Queue actions
  const handlePauseToggle = async () => {
    const isPaused = await toggleQueuePause();
    setDownloadsPaused(isPaused);
    const updatedQueue = await fetchDownloadQueue();
    setQueue(updatedQueue);
    return isPaused;
  };

  const handleQueueAction = async (
    local_id: number,
    action: "cancel" | "delete" | "retry"
  ) => {
    await executeQueueAction(local_id, action);
    const updatedQueue = await fetchDownloadQueue();
    setQueue(updatedQueue);
  };

  const handleIdentifyApplied = async (result: IdentifyApplyResponse) => {
    try {
      const updatedQueue = await fetchDownloadQueue();
      setQueue(updatedQueue);
    } catch (err) {
      console.error("Could not refresh queue after identify", err);
    }
    addNotification({
      title: "Track identified",
      message: result.warnings.length
        ? `Tagged copy created with ${result.warnings.length} warning(s).`
        : `Tagged copy saved to ${result.file_path}`,
      status: "Downloaded"
    });
  };

  const handleBatchAction = async (
    local_ids: number[],
    action: QueueBatchAction,
    options?: any
  ) => {
    await executeQueueBatchAction(local_ids, action, options);
    const updatedQueue = await fetchDownloadQueue();
    setQueue(updatedQueue);
  };

  const handleClearCompleted = async () => {
    await clearCompletedDownloads();
    const updatedQueue = await fetchDownloadQueue();
    setQueue(updatedQueue);
  };

  const handleClearFailed = async () => {
    await clearFailedDownloads();
    const updatedQueue = await fetchDownloadQueue();
    setQueue(updatedQueue);
  };

  const handleRetryFailed = async () => {
    await retryFailedDownloads();
    const updatedQueue = await fetchDownloadQueue();
    setQueue(updatedQueue);
  };

  const handleReorder = async (local_ids: string[]) => {
    return
  };

  // Accounts actions
  const handleAddAccount = async (service: string, credentials: any) => {
    const newAcc = await addAccount(service, credentials);
    const [updatedAccounts, updatedHealth] = await Promise.all([
      fetchAccounts(),
      fetchAccountHealth(),
    ]);
    setAccounts(updatedAccounts);
    setAccountHealth(updatedHealth);

    addNotification({
      title: "Account Connected",
      message: `Successfully connected ${service.toUpperCase()} worker account.`,
      status: "success",
    });
    return newAcc;
  };

  const handleRemoveAccount = async (uuid: string) => {
    const success = await removeAccount(uuid);
    const [updatedAccounts, updatedHealth] = await Promise.all([
      fetchAccounts(),
      fetchAccountHealth(),
    ]);
    setAccounts(updatedAccounts);
    setAccountHealth(updatedHealth);
    return success;
  };

  const handleRefreshAccounts = async () => {
    const [updatedAccounts, updatedHealth] = await Promise.all([
      fetchAccounts(),
      fetchAccountHealth(),
    ]);
    setAccounts(updatedAccounts);
    setAccountHealth(updatedHealth);
    return updatedAccounts;
  };

  const handleReconnectWorkers = async () => {
    const success = await reconnectAccounts();
    const [updatedAccounts, updatedHealth] = await Promise.all([
      fetchAccounts(),
      fetchAccountHealth(),
    ]);
    setAccounts(updatedAccounts);
    setAccountHealth(updatedHealth);
    return success;
  };

  // Settings actions
  const handleUpdateConfigValue = async (
    key: string,
    value: any,
    onError?: (detail: string) => void,
  ): Promise<boolean> => {
    const ok = await updateOTSConfigValue(key, value, onError);
    if (ok) {
      setConfig((prev) => ({ ...prev, [key]: value }));
      return true
    }
    return false
  };

  const handleSaveConfig = async () => {
    if (!(await saveOTSConfig())) return false;

    addNotification({
      title: "Configuration Saved",
      message: "OnTheSpot settings and profile parameters have been saved.",
      status: "success",
    });
    return true;
  };

  const handleResetConfig = async () => {
    const def = await resetOTSConfig();
    setConfig(def);
  };

  // Profiles actions
  const handleActivateProfile = async (profileId: string) => {
    await activateProfile(profileId);
    const profs = await fetchProfiles();
    setProfiles(profs);
    setConfig((prev) => ({ ...prev, active_download_profile: profileId }));
    return;
  };

  const handleSaveProfile = async (profile: DownloadProfile) => {
    const saved = await saveProfile(profile);
    const profs = await fetchProfiles();
    setProfiles(profs);
    return saved;
  };

  const handleDeleteProfile = async (profileId: string) => {
    const deleted = await deleteProfile(profileId);
    const profs = await fetchProfiles();
    setProfiles(profs);
    return deleted;
  };

  // "Check Now" in the update panel: the server asks GitHub, then the badge
  // and the panel both show the new status.
  const handleCheckForUpdates = async () => {
    setUpdateStatus(await fetchUpdateInfo(true));
  };

  // Logs actions
  const handleClearLogs = async () => {
    try {
      await clearLogs();
    } catch (err) {
      console.error("Could not clear logs", err);
      addNotification({
        title: "Could not clear logs",
        message: "The server logs were not cleared. Try again.",
        status: "error",
      });
      return;
    }
    setLogs([]);
  };

  const handleRefreshLogs = async () => {
    const updatedLogs = await fetchLogs();
    setLogs(updatedLogs);
  };

  // Counts for navigation badges
  const activeDownloadsCount = queue.filter((i) => i.item_status === "Downloading").length;
  const waitingCount = queue.filter((i) => i.item_status === "Waiting").length;
  const pendingCount = activeDownloadsCount + waitingCount;

  return (
    <>
      <AppShell
        topNav={
          <TopNav
            label="OnTheSpot"
            heading={
              <div className="flex items-center gap-2.5 py-1">
                <div className="w-8 h-8 rounded-lg bg-inverse flex items-center justify-center text-fg-on-inverse shadow-xs">
                  <Disc3 className="w-4 h-4" />
                </div>
                <div>
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-sm tracking-tight text-fg">
                      OnTheSpot
                    </span>
                    {serverVersion && <Badge variant="neutral" label={serverVersion} />}
                  </div>
                </div>
              </div>
            }
            centerContent={
              <div className="flex items-center gap-2 px-3 py-1 rounded-full bg-raised border border-line text-xs">
                <StatusDot
                  variant={serverStatus === "online" ? "success" : "error"}
                  label={serverStatus === "online" ? "Online" : "Offline"}
                />
                <span className="text-fg-muted font-medium">
                  {serverStatus === "online" ? "FastAPI Core Ready" : "Disconnected"}
                </span>
                {activeDownloadsCount > 0 && (
                  <>
                    <span className="text-fg-subtle">•</span>
                    <span className="text-success-fg font-medium">
                      {activeDownloadsCount} active download{activeDownloadsCount > 1 ? "s" : ""}
                    </span>
                  </>
                )}
              </div>
            }
            endContent={
              <div className="hidden items-center gap-2 sm:flex">
                {/* Notification History Button in place of Queue button */}
                <Button
                  variant={notificationHistoryOpen ? "primary" : "secondary"}
                  size="sm"
                  label={`History (${history.length})`}
                  icon={<Bell className="w-3.5 h-3.5 text-accent" />}
                  onClick={() => setNotificationHistoryOpen(true)}
                  id="btn-header-notifications"
                />
              </div>
            }
          />
        }
        sideNav={
          <SideNav>
            <SideNavSection title="Downloader">
              <SideNavItem
                label="Parsing & Pending"
                icon={<ListPlus className="w-4 h-4" />}
                isSelected={activeTab === "parsing"}
                onClick={() => setActiveTab("parsing")}
                endContent={
                  pendingQueue.length > 0 ? (
                    <Badge variant="warning" label={String(pendingQueue.length)} />
                  ) : undefined
                }
              />
              <SideNavItem
                label="Download Queue"
                icon={<Download className="w-4 h-4" />}
                isSelected={activeTab === "queue"}
                onClick={() => setActiveTab("queue")}
                endContent={
                  pendingCount > 0 ? (
                    <Badge variant="info" label={String(pendingCount)} />
                  ) : (
                    <span className="text-[11px] text-fg-muted font-mono">{queue.length}</span>
                  )
                }
              />
              <SideNavItem
                label="Media Accounts"
                icon={<Users className="w-4 h-4" />}
                isSelected={activeTab === "accounts"}
                onClick={() => setActiveTab("accounts")}
                endContent={
                  <Badge variant="success" label={String(accounts.length)} />
                }
              />
            </SideNavSection>

            <SideNavSection title="System">
              <SideNavItem
                label="Settings"
                icon={<Sliders className="w-4 h-4" />}
                isSelected={activeTab === "settings"}
                onClick={() => setActiveTab("settings")}
              />
              <SideNavItem
                label="Diagnostics"
                aria-label={updateStatus?.update_available ? "Diagnostics, update available" : undefined}
                icon={
                  // The dot sits on the icon so it also shows on the collapsed rail.
                  <span className="relative inline-flex">
                    <Activity className="w-4 h-4" />
                    {updateStatus?.update_available && (
                      <span
                        aria-hidden="true"
                        className="absolute -top-1 -right-1 h-2 w-2 rounded-full bg-success"
                      />
                    )}
                  </span>
                }
                isSelected={activeTab === "diagnostics"}
                onClick={() => setActiveTab("diagnostics")}
              />
              <SideNavItem
                label="Event Logs"
                icon={<Terminal className="w-4 h-4" />}
                isSelected={activeTab === "logs"}
                onClick={() => setActiveTab("logs")}
                endContent={
                  <span className="text-[11px] font-mono text-fg-muted">
                    {logs.length}
                  </span>
                }
              />
            </SideNavSection>
          </SideNav>
        }
      >
        {/* Main Content View Container */}
        <div className="max-w-7xl mx-auto pb-8">
          {activeTab === "parsing" && (
            <ParsingPendingQueue
              jobs={parsingJobs}
              pendingItems={pendingQueue}
              profiles={profiles}
              activeProfile={config.active_download_profile || ""}
              onChangeActiveProfile={handleActivateProfile}
              onParseUrl={handleParseUrl}
              onCancelJob={handleCancelJob}
              onDeleteJob={handleDeleteJob}
              onClearCompletedJobs={handleClearCompletedJobs}
              onQueuePendingItems={handleQueuePendingItems}
              onRemovePendingItems={handleRemovePendingItems}
              onClearAllPending={handleClearAllPending}
              onRefresh={handleRefreshParsingQueue}
            />
          )}

          {activeTab === "queue" && (
            <DownloadQueue
              queue={queue}
              downloadsPaused={downloadsPaused}
              profiles={profiles}
              activeProfile={config.active_download_profile || ""}
              onPauseToggle={handlePauseToggle}
              onClearCompleted={handleClearCompleted}
              onClearFailed={handleClearFailed}
              onRetryFailed={handleRetryFailed}
              onAction={handleQueueAction}
              onIdentify={setIdentifyItem}
              onBatchAction={handleBatchAction}
              onReorder={handleReorder}
            />
          )}

          {identifyItem && (
            <IdentifyTrackModal
              item={identifyItem}
              config={config}
              onClose={() => setIdentifyItem(null)}
              onApplied={handleIdentifyApplied}
            />
          )}

          {activeTab === "accounts" && (
            <AccountsManager
              accounts={accounts}
              health={accountHealth}
              onAddAccount={handleAddAccount}
              onRemoveAccount={handleRemoveAccount}
              onRefreshAccounts={handleRefreshAccounts}
              onReconnect={handleReconnectWorkers}
              onConfigureYouTubeAuthentication={configureYouTubeAuthentication}
              onUploadYouTubeCookies={uploadYouTubeCookies}
              youtubeAuthenticationMode={config.youtube_authentication_mode}
              youtubeBrowser={config.youtube_browser}
              youtubeCookieFile={config.youtube_cookie_file}
            />
          )}

          {activeTab === "settings" && (
            <SettingsPage
              config={config}
              profiles={profiles}
              activeProfile={config.active_download_profile || ""}
              onUpdateValue={handleUpdateConfigValue}
              onSave={handleSaveConfig}
              onReset={handleResetConfig}
              onActivateProfile={handleActivateProfile}
              onSaveProfile={handleSaveProfile}
              onDeleteProfile={handleDeleteProfile}
              focusField={settingsFocusField}
              onFocusHandled={() => setSettingsFocusField(undefined)}
            />
          )}

          {activeTab === "diagnostics" && (
            <DiagnosticsPanel
              wsConnected={serverStatus === "online"}
              updateStatus={updateStatus}
              onCheckForUpdates={handleCheckForUpdates}
              config={config}
            />
          )}

          {activeTab === "logs" && (
            <LogViewer
              logs={logs}
              onRefresh={handleRefreshLogs}
              onClear={handleClearLogs}
            />
          )}
        </div>
      </AppShell>

      {/* Floating Auto-dismiss Notification Banner Alert */}
      <NotificationBanner
        notifications={notifications}
        onDismiss={dismissNotification}
        disabled={config.disable_download_popups}
      />

      {/* Notification Activity History Panel / Dialog */}
      <NotificationHistory
        history={history}
        onClear={clearHistory}
        open={notificationHistoryOpen}
        onOpenChange={setNotificationHistoryOpen}
        hideTrigger={true}
      />
    </>
  );
}
