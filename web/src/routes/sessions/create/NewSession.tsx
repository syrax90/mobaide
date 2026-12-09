import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';
import { fetchAgentCapabilities } from '../../../api/agentCapabilities';
import {
  autoScanCapability,
  chatSupport,
  cliFeature,
  cliModelDetails,
  cliModelsPending,
  gitCapability,
} from '../../../protocol/dto/agentVersion';
import type { ChatStoredSession } from '../../../protocol/dto/chatSessions';
import { startAutoScan } from '../../../api/autoscanRepository';
import { codexLogin } from '../../../api/codexAuthRepository';
import { listWorktreeBases } from '../../../api/gitRepository';
import {
  createAgentCustomAgentType,
  createCustomAgentType,
  deleteAgentCustomAgentType,
  deleteCustomAgentType,
  importCustomAgentTypes,
  listCustomAgentTypes,
  type AgentCustomAgentTypes,
  type CustomAgentType,
} from '../../../api/customAgentTypeRepository';
import {
  listWorkspaces,
  reorderWorkspaces,
  type WorkspaceInfo,
} from '../../../api/workspaceRepository';
import { createSession, type CreateSessionRequest } from '../../../api/sessionRepository';
import {
  getSessionModeOrder,
  saveSessionModeOrder,
} from '../../../api/sessionModeOrderRepository';
import { ErrorState } from '../../../components/ErrorState';
import { AgentBlockNotice, useAgentBlock, useApprovalDialog } from '../../agents/AgentEncryption';
import { trimTrailingSeparator } from '../../../lib/pathCompletion';
import { queryKeys, wsBackedQueryOptions } from '../../../lib/queryKeys';
import type { SessionResponse } from '../../../protocol/dto/session';
import { customSessionTypeId } from '../../../protocol/wireSchema';
import { useSessionStore } from '../../../auth/sessionStore';
import { useLastSessionStore } from '../../../stores/lastSessionStore';
import {
  readLaunchPrefs,
  useLaunchPrefsStore,
  type LaunchPrefsSnapshot,
} from '../../../stores/launchPrefsStore';
import {
  forgetRecentPath,
  noteRecentPath,
  readRecentPaths,
} from '../../../stores/recentPaths';
import { useToastStore } from '../../../stores/toastStore';
import { useAgentEvents } from '../../../realtime';
import { upsertWorkspace } from '../../../realtime/workspacesCache';
import { upsertSession } from '../../../realtime/sessionCache';
import {
  newerSessionModeOrder,
  writeSessionModeOrder,
} from '../../../realtime/sessionModeOrderCache';
import { WorkspaceFormDialog } from '../../workspaces/WorkspaceFormDialog';
import { moveAnnouncement, moveItem, reconcileOrder } from '../../workspaces/reorder';
import { terminalPath } from '../terminalPath';
import { CodexLoginDialog } from './CodexLoginDialog';
import { ConfigStep, type WorktreeBasesView } from './ConfigStep';
import {
  CreateCustomTypeDialog,
  DeleteCustomTypeDialog,
  ImportCustomTypesDialog,
} from './CustomTypeDialogs';
import { claimImportOffer } from './customTypeImport';
import { useCustomAgentTypes, type CustomTypesScope } from '../useCustomAgentTypes';
import { ModeStep } from './ModeStep';
import { WorkspaceStep } from './WorkspaceStep';
import { effectiveWorktreeBase } from './worktreeBase';
import {
  buildConnectRequest,
  buildCreateRequest,
  buildResumeRequest,
  buildStartScanRequest,
  chatAgentKind,
  type StartScanRequest,
} from './buildCreateRequest';
import { useSecureChannelStore } from '../../../securechannel/runtime';
import { ResumeSessionDialog } from './ResumeSessionDialog';
import { parkAutoScanDraft, takeAutoScanDraft } from './autoScanDraft';
import { useAutoScanSources } from './useAutoScanSources';
import { useAutoScanTemplates } from './useAutoScanTemplates';
import { useAgentName } from '../../../voice/useDictation';
import {
  classifyAutoScanError,
  classifyCreateError,
  codexLoginErrorMessage,
  customTypeErrorMessage,
} from './createErrors';
import { applyLaunchPrefs, launchPrefsFromState } from './launchPrefs';
import { applyModeOrder, buildModeCards } from './modeCatalog';
import {
  INITIAL_WIZARD_STATE,
  autoScanSeedKey,
  isCustomMode,
  validateCustomPath,
  wizardReducer,
  type WorkspaceSelection,
  type WizardMode,
  type WizardStep,
} from './wizardState';
import {
  parseWizardLocation,
  resolveWizardLocation,
  serializeWizardLocation,
} from './wizardUrl';

/**
 * File a completed launch as the starting point for the next one.
 *
 * `snapshot` is `null` for the modes that carry no options — Terminal and
 * custom agent types — which is the same set that sends no options block on the
 * wire. `workspaceName` is absent for an ad-hoc directory; the generated request
 * type allows an explicit `null` there too, so both stand for "no workspace".
 *
 * Never allowed to throw. `persist` calls `localStorage.setItem` on every `set`
 * with no guard of its own, and this runs inside a mutation's `onSuccess`,
 * which TanStack awaits inside a try that routes any throw to `onError` — so a
 * refused write would report a session the agent has already started as a
 * failed launch, and skip the cache seed and navigation queued behind it. Same
 * rule, and the same set of causes, as `recentPaths.writePaths`.
 */
function persistLaunchPrefs(
  snapshot: LaunchPrefsSnapshot | null,
  workspaceName: string | null | undefined,
): void {
  // One guard per write, not one around both. `set` lands the in-memory half
  // before `persist` throws, so a shared block would leave the options updated
  // and the workspace name never written at all — and the next wizard in this
  // same tab would then pre-select the wrong workspace off the stale value. Each
  // write costs only its own durability.
  try {
    if (snapshot !== null) useLaunchPrefsStore.getState().setLaunchPrefs(snapshot);
  } catch {
    // Storage refused — a partitioned context, a full quota, private mode. A
    // forgotten preference is a cosmetic loss; failing the launch is not.
  }
  try {
    if (typeof workspaceName === 'string' && workspaceName !== '') {
      useLaunchPrefsStore.getState().setLastWorkspaceName(workspaceName);
    }
  } catch {
    // As above.
  }
}

/** Where a custom agent type change goes: the computer's own list, or the account's. */
interface TypeTarget {
  agentId: string;
  scope: CustomTypesScope;
}

function customTypesKey(target: TypeTarget) {
  return target.scope === 'agent'
    ? queryKeys.agentCustomAgentTypes(target.agentId)
    : queryKeys.customAgentTypes();
}

/** A type was saved before the probe said which list this computer uses. */
const CHECKING_COMPUTER = 'Still checking this computer. Try again in a moment.';

function currentUserId(): string | null {
  return useSessionStore.getState().session?.userId ?? null;
}

function sameOrder(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((item, index) => item === b[index]);
}

export function NewSession() {
  const { agentId } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  // Seeded from two places the reducer itself cannot see. The **URL**, because
  // the reducer does not survive a remount while the search params do: without
  // this a reload at `?path=/foo` would render an empty path field with
  // Continue disabled, and the user would have to retype a path the URL is
  // still carrying. And the **last successful launch of each kind**, which is
  // the whole of the prefill feature — `applyLaunchPrefs` leaves a bucket that
  // was never launched exactly as `INITIAL_WIZARD_STATE` had it, so Auto Scan
  // keeps its `skipPermissions: true` on a fresh profile. Read here rather than
  // in an effect because `persist` over `localStorage` hydrates synchronously
  // during store creation, so the first render already has the stored values;
  // and unlike `recentPaths` below there is nothing to re-read when `:agentId`
  // changes under the one component instance the router keeps, because the
  // buckets are global.
  const [state, dispatch] = useReducer(wizardReducer, searchParams, (params) => {
    const base = applyLaunchPrefs(INITIAL_WIZARD_STATE, readLaunchPrefs());
    const { selection } = parseWizardLocation(params);
    if (selection.kind !== 'customPath') return base;
    return {
      ...base,
      customPathDraft: selection.path,
      customPathError: validateCustomPath(selection.path),
    };
  });
  const [error, setError] = useState<string | null>(null);
  const [codexLoginError, setCodexLoginError] = useState<string | null>(null);
  const [showCodexLogin, setShowCodexLogin] = useState(false);
  const [showAddType, setShowAddType] = useState(false);
  const [showCreateWorkspace, setShowCreateWorkspace] = useState(false);
  const [typeDialogError, setTypeDialogError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<{ id: string; name: string } | null>(null);
  const [resumeOpen, setResumeOpen] = useState(false);
  const [resumeError, setResumeError] = useState<string | null>(null);
  // The request that hit `codex_auth_required`, re-sent verbatim once the key
  // lands. Captured rather than rebuilt so the retry cannot pick up edits.
  const pendingRequest = useRef<CreateSessionRequest | null>(null);
  // The options the in-flight launch was built from, pinned by `submit` before
  // the round trip. The config step's controls are *not* disabled while
  // submitting (only Back, Create and Cancel are), so reading live state in
  // `onSuccess` would remember a toggle the launch never carried. Deliberately
  // not cleared on error: the Codex-login retry re-sends `pendingRequest`
  // verbatim, and the prefs it should file are the original submit's.
  const pendingPrefs = useRef<LaunchPrefsSnapshot | null>(null);
  const setLastUsedSession = useLastSessionStore((state) => state.setLastUsedSession);
  // Optimistic orders shown while a drag's save is in flight, and released once
  // the saved order catches up (the `WorkspaceList` override pattern).
  const [pendingWorkspaceOrder, setPendingWorkspaceOrder] = useState<string[] | null>(null);
  const [pendingModeOrder, setPendingModeOrder] = useState<string[] | null>(null);
  const [reorderAnnouncement, setReorderAnnouncement] = useState('');

  const resolvedAgentId = agentId ?? '';

  // Read through an effect rather than once at mount: the router keeps this one
  // component instance across a change of `:agentId`, so a lazy initializer
  // would leave the previous agent's directories on screen.
  const [recentPaths, setRecentPaths] = useState<string[]>([]);
  useEffect(() => {
    setRecentPaths(readRecentPaths(resolvedAgentId));
  }, [resolvedAgentId]);

  // The wizard keeps the agent channel open for its own visit: without it
  // `projects.changed` is missed for the whole time it is mounted (and a
  // deep-linked wizard has no channel at all), and the socket would be torn
  // down and re-handshaked on every list <-> wizard transition.
  useAgentEvents(resolvedAgentId);

  const workspaces = useQuery({
    queryKey: queryKeys.workspaces(resolvedAgentId),
    queryFn: () => listWorkspaces(resolvedAgentId),
    enabled: resolvedAgentId !== '',
    ...wsBackedQueryOptions,
  });
  // The secure channel refused the call: a Retry cannot help, the reason can.
  const block = useAgentBlock(resolvedAgentId);
  // Outside the block notice: an approval pins the computer and the notice goes.
  const approval = useApprovalDialog();

  // Fetched with the first step, so the mode step already has it; the user
  // channel keeps it fresh after that (`session_mode_order.updated`).
  const modeOrder = useQuery({
    queryKey: queryKeys.sessionModeOrder(),
    // A connect-time refetch can race a save; never let the older answer win.
    // The cache is read after the await, so a save that landed meanwhile counts.
    queryFn: async () => {
      const fetched = await getSessionModeOrder();
      return newerSessionModeOrder(
        queryClient.getQueryData(queryKeys.sessionModeOrder()),
        fetched,
      );
    },
    ...wsBackedQueryOptions,
  });

  const capabilities = useQuery({
    queryKey: queryKeys.agentCapabilities(resolvedAgentId),
    queryFn: () => fetchAgentCapabilities(resolvedAgentId),
    enabled: resolvedAgentId !== '',
    // Re-probed on every wizard entry, so installing a CLI between visits
    // un-greys its card. Per *mount*, not per step: a CLI installed during a
    // single visit is not picked up until the wizard is re-entered, which the
    // disabled card's explicit reason makes survivable.
    refetchOnMount: 'always',
    // The cache dies with the visit: `refetchOnMount` alone would serve the
    // PREVIOUS visit's response while the re-probe is in flight, and treating
    // that as authoritative lets a since-downgraded agent's stale
    // `model_details` keep catalog efforts selectable (and reconciled-to)
    // until the refetch lands. With no cross-visit entry, re-entry starts
    // from `undefined` — the same optimistic absent-probe posture as a failed
    // probe, and the same fresh-state-per-visit the mobile wizards get from
    // their per-entry view models. This is the key's only observer, so the
    // zero gcTime leaks into no other screen.
    gcTime: 0,
    // A `models_pending` answer means the agent's startup enumeration was
    // still warming — without a re-probe, `staleTime: Infinity` would pin
    // that provisional shape for the whole visit. Interval refetches ignore
    // staleness, so this polls only until the warmed answer arrives.
    refetchInterval: (query) =>
      cliModelsPending(query.state.data, 'codex') ? 2000 : false,
    ...wsBackedQueryOptions,
  });

  // The custom agent types of this computer: its own list when it keeps one
  // (PROTOCOL.md "Custom agent types on the agent"), else the account's.
  const customTypes = useCustomAgentTypes(resolvedAgentId, {
    probe: { data: capabilities.data, pending: capabilities.isPending },
  });
  const computerName = useAgentName(resolvedAgentId);
  // The name of the computer that keeps the types, for the editor's note.
  const typesComputer = customTypes.scope === 'agent' ? computerName : null;
  // The account list, only to offer its types to a computer that keeps its own.
  const accountTypes = useQuery({
    queryKey: queryKeys.customAgentTypes(),
    queryFn: listCustomAgentTypes,
    enabled: customTypes.scope === 'agent',
    ...wsBackedQueryOptions,
  });
  // Only the account's types whose ID the computer does not have yet.
  const importable = useMemo((): readonly CustomAgentType[] => {
    if (customTypes.scope !== 'agent' || customTypes.types === undefined) return [];
    const onComputer = new Set(customTypes.types.map((type) => type.id));
    return (accountTypes.data ?? []).filter((type) => !onComputer.has(type.id));
  }, [customTypes.scope, customTypes.types, accountTypes.data]);
  // The agent the import dialog is open for; it closes when the route moves on.
  const [importFor, setImportFor] = useState<string | null>(null);

  const location = useMemo(() => parseWizardLocation(searchParams), [searchParams]);

  const workspace = useMemo(() => {
    const selection = location.selection;
    if (selection.kind !== 'stored') return null;
    return workspaces.data?.find((entry) => entry.name === selection.name) ?? null;
  }, [workspaces.data, location.selection]);

  // Fetched only while the picker can show: the config step of a launch mode,
  // a stored git workspace with a worktree requested, and an agent that has the
  // route. Re-read on each visit; `git.changed` invalidates it (see the key).
  const worktreeBaseWorkspace =
    location.step === 'config' &&
    location.mode !== null &&
    location.mode !== 'auto_scan' &&
    workspace?.is_git === true &&
    state.git.worktree &&
    gitCapability(capabilities.data, 'worktree_base')
      ? workspace.name
      : null;
  const worktreeBasesQuery = useQuery({
    queryKey: queryKeys.worktreeBases(resolvedAgentId, worktreeBaseWorkspace ?? ''),
    queryFn: () => listWorktreeBases(resolvedAgentId, worktreeBaseWorkspace ?? ''),
    enabled: resolvedAgentId !== '' && worktreeBaseWorkspace !== null,
  });
  // A failed refetch keeps the last good list usable.
  const worktreeBases: WorktreeBasesView = {
    status:
      worktreeBasesQuery.data !== undefined
        ? 'ready'
        : worktreeBasesQuery.isError
          ? 'error'
          : 'loading',
    bases: worktreeBasesQuery.data,
    retry: () => {
      void worktreeBasesQuery.refetch();
    },
  };

  // `null` for an agent from before the Auto Scan sources delta, and while the
  // probe has not answered: ConfigStep waits on `capabilities.isPending`.
  const scanCapability = useMemo(() => autoScanCapability(capabilities.data), [capabilities.data]);

  const autoScanTemplates = useAutoScanTemplates(
    resolvedAgentId,
    resolvedAgentId !== '' &&
      location.step === 'config' &&
      location.mode === 'auto_scan' &&
      scanCapability !== null,
  );

  const autoScanSources = useAutoScanSources({
    agentId: resolvedAgentId,
    workspace,
    active:
      location.step === 'config' &&
      location.mode === 'auto_scan' &&
      scanCapability !== null &&
      workspace !== null,
    source: state.autoScanSetup.source,
    githubSetup: scanCapability?.githubSetup === true,
    onSetupSession: (session, origin) => {
      // Seeded before navigating, as `create.onSuccess` does, so the terminal
      // does not take the not-yet-listed session for an ended one.
      queryClient.setQueryData<SessionResponse[]>(
        queryKeys.sessions(origin.agentId),
        (current) => upsertSession(current ?? [], session),
      );
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions(origin.agentId) });
      // The user moved to another agent or workspace meanwhile: the choices on
      // screen are not the ones this terminal is for, and the move stands.
      if (origin.agentId !== resolvedAgentId || origin.workspaceName !== workspace?.name) {
        useToastStore
          .getState()
          .show('The GitHub setup terminal opened. Find it in the sessions list.', 'info');
        return;
      }
      // Park the choices first: leaving unmounts the reducer, and Back from
      // the terminal (or the next Auto Scan for this workspace in this tab)
      // takes them back.
      parkAutoScanDraft(origin.agentId, origin.workspaceName, {
        setup: state.autoScanSetup,
        bucket: state.autoScan,
        agents: state.autoScanAgents,
      });
      useToastStore
        .getState()
        .show('When the command is done, go back to continue with Auto Scan.', 'info');
      // A push, unlike a launch: Back must return to this wizard, which then
      // checks GitHub again on mount.
      void navigate(terminalPath(origin.agentId, session.session_id));
    },
  });

  const cards = useMemo(
    () =>
      buildModeCards({
        capabilities: capabilities.data,
        workspace,
        customTypes: customTypes.types ?? [],
      }),
    [capabilities.data, workspace, customTypes.types],
  );

  const orderedCards = useMemo(
    () => applyModeOrder(cards, pendingModeOrder ?? modeOrder.data?.order ?? []),
    [cards, pendingModeOrder, modeOrder.data],
  );

  const workspaceView = reconcileOrder(workspaces.data ?? [], pendingWorkspaceOrder);
  useEffect(() => {
    if (pendingWorkspaceOrder !== null && workspaceView.pendingOrder === null) {
      setPendingWorkspaceOrder(null);
    }
  }, [pendingWorkspaceOrder, workspaceView.pendingOrder]);

  // One save at a time per list, in the order the drops happened: a later drop
  // can never be overtaken by an earlier one's slower round trip.
  // The newest order each list asked for. A queued save that a later move
  // replaced is skipped, so holding an arrow key on a handle costs two writes
  // (the one in flight and the last), not one per row passed.
  const latestModeOrder = useRef<string[] | null>(null);
  // Keyed by agent: the router keeps this one component across a change of
  // `:agentId`, and a save queued for one agent must not be skipped because the
  // user then dropped on another.
  const latestWorkspaceOrder = useRef(new Map<string, string[]>());

  // The save carries the agent it was made on: the options of a pending
  // mutation follow the current render, so reading `resolvedAgentId` here could
  // send one agent's names to another, or cache them under its key.
  const saveWorkspaceOrder = useMutation({
    mutationFn: ({ names, agentId }: { names: string[]; agentId: string }) =>
      latestWorkspaceOrder.current.get(agentId) === names
        ? reorderWorkspaces(agentId, names)
        : Promise.resolve(null),
    // A constant id: TanStack copies the current options into a pending
    // mutation on every render, so an id built from the route would move a
    // queued save into another agent's queue and strand it there.
    scope: { id: 'workspace-order' },
    onSuccess: (next, { names, agentId }) => {
      if (next === null) return;
      queryClient.setQueryData<WorkspaceInfo[]>(queryKeys.workspaces(agentId), next);
      setPendingWorkspaceOrder((current) =>
        current !== null && sameOrder(current, names) ? null : current,
      );
    },
    onError: (_cause, { names }) => {
      setPendingWorkspaceOrder((current) =>
        current !== null && sameOrder(current, names) ? null : current,
      );
      useToastStore.getState().show('Reorder failed — reverted.', 'error');
    },
  });

  const saveModeOrder = useMutation({
    mutationFn: ({ order, userId }: { order: string[]; userId: string | null }) =>
      // Also skipped once the account changed: the queued save would otherwise
      // write this account's order with the next account's token.
      latestModeOrder.current === order && currentUserId() === userId
        ? saveSessionModeOrder(order)
        : Promise.resolve(null),
    scope: { id: 'session-mode-order' },
    onSuccess: (saved, { order, userId }) => {
      if (saved === null || currentUserId() !== userId) return;
      writeSessionModeOrder(queryClient, saved);
      setPendingModeOrder((current) =>
        current !== null && sameOrder(current, order) ? null : current,
      );
    },
    onError: (_cause, { order }) => {
      setPendingModeOrder((current) =>
        current !== null && sameOrder(current, order) ? null : current,
      );
      useToastStore.getState().show('Reorder failed — reverted.', 'error');
    },
  });

  const moveWorkspace = (from: number, to: number) => {
    const names = workspaceView.workspaces.map((entry) => entry.name);
    const moved = names[from];
    if (moved === undefined) return;
    const next = moveItem(names, from, to);
    setPendingWorkspaceOrder(next);
    setReorderAnnouncement(moveAnnouncement(moved, to, names.length));
    latestWorkspaceOrder.current.set(resolvedAgentId, next);
    saveWorkspaceOrder.mutate({ names: next, agentId: resolvedAgentId });
  };

  const moveModeCard = (from: number, to: number) => {
    const moved = orderedCards[from];
    if (moved === undefined) return;
    const next = moveItem(
      orderedCards.map((card) => card.mode),
      from,
      to,
    );
    setPendingModeOrder(next);
    setReorderAnnouncement(moveAnnouncement(moved.title, to, orderedCards.length));
    latestModeOrder.current = next;
    saveModeOrder.mutate({ order: next, userId: currentUserId() });
  };

  const isModeSelectable = useCallback(
    (mode: WizardMode) => {
      const card = cards.find((entry) => entry.mode === mode);
      // A mode with no card is one whose custom type vanished mid-wizard. It
      // stays selectable on purpose (iOS): the launch then surfaces the relay's
      // 404 instead of silently degrading to a plain Terminal.
      return card === undefined ? isCustomMode(mode) : card.enabled;
    },
    [cards],
  );

  const go = useCallback(
    (next: { step: WizardStep; mode?: WizardMode | null }, replace = false) => {
      setSearchParams(
        serializeWizardLocation({
          step: next.step,
          mode: next.mode === undefined ? location.mode : next.mode,
          selection: location.selection,
        }),
        { replace },
      );
    },
    [location.mode, location.selection, setSearchParams],
  );

  /**
   * Leave the workspace step.
   *
   * One **push**, never a replace of this entry followed by a push of the next:
   * two `setSearchParams` in one handler race the data router, which aborts the
   * in-flight navigation when the second arrives — and the dropped one would be
   * the replace, silently degrading to this anyway. `MemoryRouter` is
   * declarative and synchronous, so the tests would not show it either.
   *
   * The cost is that browser Back returns to the workspace step as it was
   * *before* the click, which can name a different workspace than the one just
   * picked. The wizard's own Back carries the selection (`go` preserves it), so
   * the row comes back highlighted and a picked directory comes back in the
   * field.
   */
  const advanceToMode = useCallback(
    (selection: WorkspaceSelection) => {
      setSearchParams(serializeWizardLocation({ step: 'mode', mode: null, selection }));
    },
    [setSearchParams],
  );

  // Keep the URL honest: a hand-edited or stale deep link is replaced rather
  // than rendered against state that cannot support it.
  useEffect(() => {
    const clamp = resolveWizardLocation({
      requested: location,
      workspaces: workspaces.data,
      isModeSelectable,
    });
    if (clamp === null) return;
    // The invalid-custom-path branch clamps to the location it is already at, so
    // without this guard the effect re-writes an identical URL on every dep
    // change — and browsers hard-cap `history.replaceState` (Safari throws at
    // 100 per 30s rather than degrading).
    const next = serializeWizardLocation(clamp);
    if (next.toString() !== searchParams.toString()) {
      setSearchParams(next, { replace: true });
    }
  }, [location, workspaces.data, isModeSelectable, searchParams, setSearchParams]);

  // The URL owns the selection, so a history navigation that changes it has to
  // reach the draft too — otherwise Back can land on a workspace step whose URL
  // says `path=/foo` while the field is blank and Continue is disabled.
  const urlPath =
    location.selection.kind === 'customPath' ? location.selection.path : null;
  useEffect(() => {
    dispatch({ type: 'syncCustomPathFromUrl', path: urlPath });
    // Keyed on `urlPath` alone, deliberately. Typing never writes the URL, so
    // this fires only when a navigation actually changed the selection — which
    // is why clearing on `null` cannot wipe what the user is typing, and why
    // adding `customPathDraft` to the deps would make it do exactly that.
    //
    // Picking a recent directory dispatches the draft *and* navigates, so this
    // re-dispatches the value the click already set. Idempotent, one extra
    // render, and not a reason to drop either half: the click's dispatch is
    // what keeps a directory that fails validation on screen, where no
    // navigation happens at all.
  }, [urlPath]);

  // Once the probe resolves, reconcile a restored Codex effort against what
  // this agent can accept: an agent advertising no `model_details` may still
  // 422 catalog efforts (pre-catalog wire schema), so the reducer drops an
  // out-of-vocabulary value back to the default. Keyed on the probe result —
  // a failed probe (undefined) reconciles nothing, same optimistic posture as
  // the availability flags. A `models_pending` response reconciles nothing
  // either: the agent's enumeration is still warming, so the absent details
  // are provisional — and the marker itself proves a catalog-era agent, so
  // keeping the persisted effort is safe, not just optimistic. The
  // refetchInterval below re-probes until the warmup answer arrives.
  const codexDetails = useMemo(() => {
    if (capabilities.data === undefined) return undefined;
    if (cliModelsPending(capabilities.data, 'codex')) return undefined;
    return cliModelDetails(capabilities.data, 'codex');
  }, [capabilities.data]);
  useEffect(() => {
    if (codexDetails === undefined) return;
    dispatch({ type: 'reconcileCodexEffort', details: codexDetails });
  }, [codexDetails]);

  // Seeded once per agent and workspace, so re-entering the step never discards edits.
  // A draft parked on the way to the GitHub setup terminal wins over the
  // agent's saved choices: it is newer, and it was never saved anywhere.
  useEffect(() => {
    if (location.mode !== 'auto_scan' || workspace === null) return;
    const seedKey = autoScanSeedKey(resolvedAgentId, workspace.name);
    const parked = takeAutoScanDraft(resolvedAgentId, workspace.name);
    if (parked !== null) {
      dispatch({ type: 'restoreAutoScanDraft', seedKey, draft: parked });
    }
    dispatch({ type: 'seedAutoScanPrompt', seedKey, prompt: workspace.auto_scan_prompt ?? '' });
    dispatch({ type: 'seedAutoScanSetup', seedKey, saved: workspace.auto_scan });
  }, [location.mode, workspace, resolvedAgentId]);

  // Each step starts at the top of the page: a long step left scrolled down
  // would otherwise open the next one in the middle (the Auto Scan intro and
  // templates sit at its top). Only on a change, never on mount, and not when
  // the page is already there.
  const shownStep = useRef(location.step);
  useEffect(() => {
    if (shownStep.current === location.step) return;
    shownStep.current = location.step;
    if (window.scrollY === 0) return;
    window.scrollTo({
      top: 0,
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
    });
  }, [location.step]);

  // Pre-select the workspace the last session was launched against — iOS's
  // `applyWorkspacePrefill`, translated to the model where the URL owns the
  // selection. It only *highlights*: writing `step: 'workspace'` explicitly
  // rather than going through `advanceToMode` is what keeps a remembered
  // workspace from launching the wizard past a screen the user never saw, now
  // that picking one advances. One shot per mount, and the latch arms only
  // once an empty workspace step has actually been reached: the clamp effect
  // above runs first and may still be redirecting a stale deep link, so arming
  // on the list's arrival alone would spend the one attempt on a step that is
  // about to be redirected away. A
  // name the agent no longer has is silently skipped, exactly as on mobile, and
  // `replace` keeps the pre-fill out of history so Back still leaves the wizard.
  // Keyed by agent rather than a bare flag, for the reason `recentPaths` reads
  // through an effect: the router keeps this one component instance across a
  // change of `:agentId`, so a boolean latch would leave the second agent
  // without a pre-fill for the rest of the visit.
  const workspacePrefilledFor = useRef<string | null>(null);
  useEffect(() => {
    if (workspacePrefilledFor.current === resolvedAgentId || workspaces.data === undefined) return;
    if (location.step !== 'workspace' || location.selection.kind !== 'none') return;
    workspacePrefilledFor.current = resolvedAgentId;
    const name = readLaunchPrefs().lastWorkspaceName;
    if (name === null) return;
    if (!workspaces.data.some((entry) => entry.name === name)) return;
    setSearchParams(
      serializeWizardLocation({
        step: 'workspace',
        mode: null,
        selection: { kind: 'stored', name },
      }),
      { replace: true },
    );
  }, [workspaces.data, location.step, location.selection.kind, resolvedAgentId, setSearchParams]);

  const create = useMutation({
    mutationFn: (request: CreateSessionRequest) => createSession(resolvedAgentId, request),
    onSuccess: (session, request) => {
      setShowCodexLogin(false);
      pendingRequest.current = null;
      // Guarded for the reason spelled out on `persistLaunchPrefs`: this is a
      // `persist`-backed store too, so a refused write here would abort the
      // rest of this handler and report the launch as failed.
      try {
        setLastUsedSession(resolvedAgentId, session.session_id);
      } catch {
        // Storage refused; auto-resume simply will not return here.
      }
      // Recorded off the request the mutation actually sent, never off live
      // state: the wizard stays interactive while the POST is in flight, so a
      // path typed meanwhile would otherwise be filed as a directory nobody
      // launched (iOS pins both halves before the round trip). `cwd` is
      // undefined for a stored workspace, which is what keeps those out of the
      // bucket; the re-validation covers a `?path=` deep link.
      if (typeof request.cwd === 'string' && validateCustomPath(request.cwd) === null) {
        noteRecentPath(resolvedAgentId, request.cwd);
      }
      // Remember how this kind was launched, for the next wizard. The values
      // are the pinned ones; the *workspace* comes off the request, which is
      // present only for a stored selection — an ad-hoc directory stays a
      // recent and never becomes the last-used workspace, as on both mobile
      // clients. Terminal and custom types pin `null` and so file nothing.
      persistLaunchPrefs(pendingPrefs.current, request.project_name);
      // Seed the row synchronously, before navigating. The terminal treats
      // "absent from a synced list" as proof the session is gone and leaves, so
      // the gap between this create and the reconciling snapshot below would
      // otherwise bounce the user straight back out of the session they just
      // made. Idempotently replaced by whichever of the two arrives next.
      queryClient.setQueryData<SessionResponse[]>(
        queryKeys.sessions(resolvedAgentId),
        (current) => upsertSession(current ?? [], session),
      );
      // The agent's `sessions.changed` normally carries the new row; this covers
      // the socket being down, where REST still works and the list would
      // otherwise be missing the session the user is now sitting in. Same
      // fallback the stop mutation carries.
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions(resolvedAgentId) });
      void navigate(terminalPath(resolvedAgentId, session.session_id), { replace: true });
    },
    onError: (cause, request) => {
      const failure = classifyCreateError(cause, request, {
        encrypted: useSecureChannelStore.getState().pinned.has(resolvedAgentId),
        localCustomTypes: customTypes.scope === 'agent',
      });
      if (failure.kind === 'codexAuthRequired') {
        // A Codex resume, too: the sign-in re-sends that same request.
        pendingRequest.current = request;
        setResumeOpen(false);
        setCodexLoginError(null);
        setShowCodexLogin(true);
        return;
      }
      // A resume failure belongs to the picker, which is still open over the
      // config step and would hide a message written there.
      if (request.chat_resume_id !== undefined && request.chat_resume_id !== null) {
        setResumeError(failure.message);
        return;
      }
      if (failure.kind === 'customTypeDeleted') {
        // Refresh so the stale card disappears with the message: the list of
        // this computer when it keeps one, and the account list.
        void queryClient.invalidateQueries({
          queryKey: queryKeys.agentCustomAgentTypes(resolvedAgentId),
        });
        void queryClient.invalidateQueries({ queryKey: queryKeys.customAgentTypes() });
      }
      // Close the login dialog before reporting anything else. It is a native
      // `<dialog>` on the top layer, so the page behind it is inert — a message
      // written to the config step would be invisible, and the dialog would sit
      // there re-enabled with no feedback, inviting the user to re-submit a key
      // that was never the problem (session cap, agent update required, workspace
      // deleted between login and launch).
      setShowCodexLogin(false);
      pendingRequest.current = null;
      setError(failure.message);
    },
  });

  const scan = useMutation({
    mutationFn: (request: StartScanRequest) => startAutoScan(resolvedAgentId, request),
    onSuccess: (_result, request) => {
      persistLaunchPrefs(pendingPrefs.current, request.project_name);
      useToastStore.getState().show(`Auto scan started for "${request.project_name}"`, 'success');
      // The monitor screen is WEB-10; the scan's sessions arrive on the list via
      // `sessions.changed`, so that is the honest destination for now.
      void navigate('/', { replace: true });
    },
    onError: (cause) => {
      setError(classifyAutoScanError(cause));
    },
  });

  const login = useMutation({
    mutationFn: (apiKey: string) => codexLogin(resolvedAgentId, apiKey),
    // TanStack keeps each `mutate` call's variables on the mutation entry for
    // `gcTime` after it settles, which for this one would leave the API key
    // readable app-wide (`getMutationCache().getAll()`) minutes after the dialog
    // closed. Drop the entry immediately instead; the dialog's own error text
    // lives in `codexLoginError`, so nothing reads post-settle state.
    gcTime: 0,
    onSettled: () => {
      login.reset();
    },
    onSuccess: (authenticated) => {
      if (!authenticated) {
        // The agent does not send this today, but the schema allows it and a
        // silent retry would re-fail with the same 409 and loop the dialog.
        setCodexLoginError('Codex rejected that API key.');
        return;
      }
      const request = pendingRequest.current;
      if (request !== null) create.mutate(request);
    },
    onError: (cause) => {
      setCodexLoginError(codexLoginErrorMessage(cause));
    },
  });

  // Each change carries the list it was made in: the options of a pending
  // mutation follow the current render, and the route can move to another
  // computer meanwhile.
  const addType = useMutation({
    mutationFn: ({ input, agentId, scope }: TypeTarget & { input: { name: string; command: string } }) =>
      scope === 'unknown'
        ? Promise.reject(new Error(CHECKING_COMPUTER))
        : scope === 'agent'
          ? createAgentCustomAgentType(agentId, input)
          : createCustomAgentType(input),
    onSuccess: async (_type, target) => {
      setShowAddType(false);
      setTypeDialogError(null);
      await queryClient.invalidateQueries({ queryKey: customTypesKey(target) });
    },
    onError: (cause) => {
      setTypeDialogError(customTypeErrorMessage(cause));
    },
  });

  // On a computer that keeps its own list, a delete keeps the saved shortcuts of
  // the kind: another computer can have a type with the same ID.
  const removeType = useMutation({
    mutationFn: ({ typeId, agentId, scope }: TypeTarget & { typeId: string }) =>
      scope === 'agent' ? deleteAgentCustomAgentType(agentId, typeId) : deleteCustomAgentType(typeId),
    onSuccess: async (_result, target) => {
      setDeleteTarget(null);
      setTypeDialogError(null);
      // The selected mode may have just disappeared; the clamp effect handles it.
      if (location.mode === `custom_${target.typeId}`) go({ step: 'mode', mode: null }, true);
      await queryClient.invalidateQueries({ queryKey: customTypesKey(target) });
    },
    onError: (cause) => {
      setTypeDialogError(customTypeErrorMessage(cause));
    },
  });

  // Import and Skip both answer the computer, which then sets `import_done`.
  const importTypes = useMutation({
    mutationFn: ({ agentId, types }: { agentId: string; types: CustomAgentType[] }) =>
      importCustomAgentTypes(agentId, types),
    onSuccess: (result, { agentId, types }) => {
      queryClient.setQueryData<AgentCustomAgentTypes>(queryKeys.agentCustomAgentTypes(agentId), {
        types: result.types,
        importDone: result.importDone,
      });
      // A skip has nothing to report.
      if (types.length === 0) setImportFor(null);
    },
  });

  // Offered by itself once per computer in this app run, where the custom
  // types are listed: the mode step of a computer that keeps its own list,
  // has not answered the import yet, and the account list has types.
  const offerImport =
    location.step === 'mode' &&
    customTypes.scope === 'agent' &&
    customTypes.importDone === false &&
    importable.length > 0;
  const { reset: resetImport } = importTypes;
  useEffect(() => {
    if (offerImport && claimImportOffer(resolvedAgentId)) {
      resetImport();
      setImportFor(resolvedAgentId);
    }
  }, [offerImport, resolvedAgentId, resetImport]);

  const submit = () => {
    if (location.mode === null) return;
    setError(null);
    // The URL owns the selection, not the reducer: the reducer resets on every
    // remount (reload, deep link, Back into the wizard) while the search params
    // survive, so reading `state.selection` here would silently build nothing.
    // `parseWizardLocation` trims the custom path exactly as the reducer does,
    // and `resolveWizardLocation` has already clamped an unknown workspace or a
    // non-absolute path back to step one, so this cannot be invalid.
    // The picker's shown value is what goes out; `null` (agent default) while
    // the list is loading or failed, or when the picker is hidden.
    const worktreeBase =
      worktreeBaseWorkspace === null
        ? null
        : effectiveWorktreeBase(state.worktreeBasePick, worktreeBaseWorkspace, worktreeBases.bases);
    const context = {
      state: { ...state, selection: location.selection },
      mode: location.mode,
      workspace,
      chat: chatSupport(capabilities.data, chatAgentKind(location.mode) ?? 'claude'),
      worktreeBase,
      autoScan: scanCapability,
      autoScanChat: chatSupport(capabilities.data, state.autoScanSetup.cli ?? 'claude'),
      codexAutoReview: cliFeature(capabilities.data, 'codex', 'auto_review'),
      copilotSandbox: cliFeature(capabilities.data, 'copilot', 'sandbox'),
    };
    const request =
      location.mode === 'auto_scan'
        ? buildStartScanRequest(context)
        : buildCreateRequest(context);
    // Pinned in the same synchronous pass that builds the request, so the two
    // are provably the same snapshot of the options.
    pendingPrefs.current = launchPrefsFromState(state, location.mode);
    if (request === null) {
      // Never fail silently: a null here means the selection did not survive
      // (or, for Auto Scan, a source or agent is missing), and a dead button
      // with no message is the worst possible symptom.
      setError(
        location.mode === 'auto_scan' && location.selection.kind === 'stored'
          ? 'Choose where to find issues and an AI agent before starting.'
          : 'Pick a workspace before launching.',
      );
      return;
    }
    if (location.mode === 'auto_scan') {
      scan.mutate(request as StartScanRequest);
    } else {
      create.mutate(request as CreateSessionRequest);
    }
  };

  const connectProvider = () => {
    if (location.mode !== 'opencode') return;
    setError(null);
    const request = buildConnectRequest({
      state: { ...state, selection: location.selection },
      mode: location.mode,
      workspace,
    });
    if (request === null) {
      setError('Pick a workspace before launching.');
      return;
    }
    // A sign-in is not a launch of the agent: its options are not remembered.
    pendingPrefs.current = null;
    create.mutate(request);
  };

  const resume = (stored: ChatStoredSession) => {
    setResumeError(null);
    const open = stored.open_session_id;
    if (open !== undefined) {
      setResumeOpen(false);
      try {
        setLastUsedSession(resolvedAgentId, open);
      } catch {
        // Storage refused; auto-resume simply will not return here.
      }
      void navigate(terminalPath(resolvedAgentId, open));
      return;
    }
    const kind = chatAgentKind(location.mode);
    if (location.mode === null || kind === null) return;
    const context = {
      state: { ...state, selection: location.selection },
      mode: location.mode,
      workspace,
      codexAutoReview: cliFeature(capabilities.data, 'codex', 'auto_review'),
      copilotSandbox: cliFeature(capabilities.data, 'copilot', 'sandbox'),
    };
    pendingPrefs.current = launchPrefsFromState(state, kind);
    create.mutate(buildResumeRequest(context, kind, stored));
  };
  const resumeKind = chatAgentKind(location.mode);
  const resumeChat = chatSupport(capabilities.data, resumeKind ?? 'claude');

  const resumeFolder =
    location.selection.kind === 'stored'
      ? (workspace?.path ?? null)
      : location.selection.kind === 'customPath'
        ? location.selection.path
        : null;
  const resuming =
    create.isPending && typeof create.variables.chat_resume_id === 'string'
      ? create.variables.chat_resume_id
      : null;

  if (agentId === undefined) {
    return (
      <section className="page">
        <h1>Agent not specified</h1>
        <Link to="/">Back to sessions</Link>
      </section>
    );
  }

  const submitting =
    create.isPending || scan.isPending || login.isPending || autoScanSources.githubSetupPending;

  return (
    <section className="page wizard">
      <header className="page-header">
        <h1>New session</h1>
        {/*
          Gated like ConfigStep's Back and Create: a mutation's `onSuccess` runs
          even after this unmounts, so leaving mid-launch would yank the user out
          of the list and into a session they thought they had cancelled.
        */}
        <Link
          to="/"
          className="button"
          aria-disabled={submitting}
          onClick={(event) => {
            if (submitting) event.preventDefault();
          }}
        >
          Cancel
        </Link>
      </header>

      <ol className="wizard-steps">
        {(['workspace', 'mode', 'config'] as const).map((step) => (
          <li
            key={step}
            className={`wizard-step${location.step === step ? ' wizard-step-current' : ''}`}
            aria-current={location.step === step ? 'step' : undefined}
          >
            {step === 'workspace' ? 'Workspace' : step === 'mode' ? 'Agent' : 'Options'}
          </li>
        ))}
      </ol>

      {workspaces.isPending ? (
        <p className="page-note state-loading">Loading workspaces…</p>
      ) : workspaces.isError ? (
        block !== null ? (
          <AgentBlockNotice block={block} onApproveFromOtherDevice={approval.open} />
        ) : (
          <ErrorState
            message="Failed to load workspaces."
            onRetry={() => void workspaces.refetch()}
          />
        )
      ) : location.step === 'workspace' ? (
        <WorkspaceStep
          agentId={resolvedAgentId}
          workspaces={workspaceView.workspaces}
          selection={location.selection}
          customPathDraft={state.customPathDraft}
          customPathError={state.customPathError}
          recentPaths={recentPaths}
          onForgetRecent={(path) => {
            forgetRecentPath(resolvedAgentId, path);
            // Re-read rather than filter locally, so what the list shows is
            // always what storage holds (iOS `refreshRecentCustomPaths`).
            setRecentPaths(readRecentPaths(resolvedAgentId));
          }}
          onSelectWorkspace={(workspace) => {
            // The reducer still runs, for what the URL does not carry: it
            // clears a half-typed path and drops the worktree bucket for a
            // workspace that is not a repo. `syncCustomPathFromUrl` cannot do the
            // first — its key stays `null` across this navigation, so it never
            // fires.
            dispatch({ type: 'selectStoredWorkspace', workspace });
            advanceToMode({ kind: 'stored', name: workspace.name });
          }}
          onSelectRecentPath={(path) => {
            // Fill the field first, so a directory that cannot be launched
            // stays on screen under its own error instead of flashing the next
            // step and being bounced back by the clamp. Only a hand-edited
            // storage blob can hold one: `noteRecentPath` is fed cwds the
            // launch already validated.
            dispatch({ type: 'setCustomPathDraft', draft: path });
            const trimmed = path.trim();
            if (validateCustomPath(trimmed) !== null) return;
            advanceToMode({ kind: 'customPath', path: trimmed });
          }}
          onCreateWorkspace={() => {
            setShowCreateWorkspace(true);
          }}
          onMoveWorkspace={moveWorkspace}
          // The custom-path field writes the reducer only. Per keystroke it
          // would be a router navigation and a `history.replaceState` per
          // character, which browsers rate-limit (Safari throws past 100 in
          // 30s); the draft reaches the URL once, on the act that leaves the
          // step.
          dispatch={dispatch}
          onContinue={() => {
            // Reachable only for a path typed by hand — a workspace row and a
            // recent both advance on their own click. The child's `disabled` is
            // an affordance, not an invariant this container may lean on, and
            // `validateCustomPath` refuses the empty draft under the same call.
            const draft = trimTrailingSeparator(state.customPathDraft.trim());
            if (validateCustomPath(draft) !== null) return;
            advanceToMode({ kind: 'customPath', path: draft });
          }}
        />
      ) : location.step === 'mode' ? (
        <ModeStep
          cards={orderedCards}
          onSelect={(mode) => {
            go({ step: 'config', mode });
          }}
          onAddCustomType={() => {
            setTypeDialogError(null);
            setShowAddType(true);
          }}
          onDeleteCustomType={(mode) => {
            const id = customSessionTypeId(mode);
            const match = customTypes.types?.find((type) => type.id === id);
            if (id !== null && match !== undefined) {
              setTypeDialogError(null);
              setDeleteTarget({ id, name: match.name });
            }
          }}
          onMoveCard={moveModeCard}
          onBack={() => {
            go({ step: 'workspace', mode: null });
          }}
          localCustomTypes={customTypes.scope === 'agent'}
          onImportCustomTypes={
            importable.length > 0
              ? () => {
                  resetImport();
                  setImportFor(resolvedAgentId);
                }
              : undefined
          }
        />
      ) : location.mode !== null ? (
        <ConfigStep
          mode={location.mode}
          state={state}
          selection={location.selection}
          workspace={workspace}
          capabilities={capabilities.data}
          customTypes={customTypes.types ?? []}
          worktreeBases={worktreeBases}
          submitting={submitting}
          error={error}
          dispatch={dispatch}
          onSubmit={submit}
          onBack={() => {
            go({ step: 'mode', mode: null });
          }}
          onContinueSession={() => {
            setResumeError(null);
            setResumeOpen(true);
          }}
          onConnectProvider={connectProvider}
          capabilitiesPending={capabilities.isPending}
          autoScanSources={scanCapability !== null ? autoScanSources : undefined}
          autoScanTemplates={scanCapability !== null ? autoScanTemplates : undefined}
        />
      ) : null}

      {resumeOpen && resumeKind !== null && (
        <ResumeSessionDialog
          agentId={resolvedAgentId}
          kind={resumeKind}
          live={resumeChat.kind === 'available' && resumeChat.live}
          folder={resumeFolder}
          opening={resuming}
          error={resumeError}
          onPick={resume}
          onClose={() => {
            setResumeOpen(false);
          }}
        />
      )}

      {/* Outside the steps, so a re-render of the rows cannot drop the region. */}
      <p className="visually-hidden" role="status" aria-live="polite">
        {reorderAnnouncement}
      </p>

      {showCodexLogin && (
        <CodexLoginDialog
          busy={login.isPending || create.isPending}
          error={codexLoginError}
          onSubmit={(apiKey) => {
            login.mutate(apiKey);
          }}
          onCancel={() => {
            setShowCodexLogin(false);
            pendingRequest.current = null;
          }}
        />
      )}

      {showCreateWorkspace && (
        <WorkspaceFormDialog
          agentId={resolvedAgentId}
          editing={null}
          onCreated={(created) => {
            // Seed before advancing: the clamp effect sends a `?workspace=` the
            // list does not hold back to step one, and neither the dialog's
            // refetch nor the `projects.changed` echo is guaranteed to have
            // landed. Idempotently replaced by whichever arrives next, as the
            // session seed in `create.onSuccess` is.
            queryClient.setQueryData<WorkspaceInfo[]>(
              queryKeys.workspaces(resolvedAgentId),
              (current) => upsertWorkspace(current ?? [], created),
            );
            dispatch({ type: 'selectStoredWorkspace', workspace: created });
            advanceToMode({ kind: 'stored', name: created.name });
          }}
          onClose={() => {
            setShowCreateWorkspace(false);
          }}
        />
      )}

      {showAddType && (
        <CreateCustomTypeDialog
          busy={addType.isPending}
          error={typeDialogError}
          computerName={typesComputer}
          onSubmit={(input) => {
            addType.mutate({ input, agentId: resolvedAgentId, scope: customTypes.scope });
          }}
          onCancel={() => {
            setShowAddType(false);
          }}
        />
      )}

      {deleteTarget !== null && (
        <DeleteCustomTypeDialog
          name={deleteTarget.name}
          busy={removeType.isPending}
          error={typeDialogError}
          computerName={typesComputer}
          onConfirm={() => {
            removeType.mutate({
              typeId: deleteTarget.id,
              agentId: resolvedAgentId,
              scope: customTypes.scope,
            });
          }}
          onCancel={() => {
            setDeleteTarget(null);
          }}
        />
      )}

      {approval.dialog}

      {importFor === resolvedAgentId &&
        (importable.length > 0 || importTypes.isPending || importTypes.data !== undefined) && (
        <ImportCustomTypesDialog
          // A new list starts with every type selected again.
          key={resolvedAgentId}
          computerName={computerName}
          types={importable}
          busy={importTypes.isPending}
          error={importTypes.isError ? customTypeErrorMessage(importTypes.error) : null}
          result={
            importTypes.data !== undefined && importTypes.variables.agentId === resolvedAgentId
              ? importTypes.data
              : null
          }
          onImport={(selected) => {
            importTypes.mutate({ agentId: resolvedAgentId, types: selected });
          }}
          onSkip={() => {
            importTypes.mutate({ agentId: resolvedAgentId, types: [] });
          }}
          onClose={() => {
            setImportFor(null);
          }}
        />
      )}
    </section>
  );
}
