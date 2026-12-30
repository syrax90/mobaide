import { memo, useEffect, useRef, useState, type CSSProperties, type ToggleEvent } from 'react';
import type { ChatSessionModel } from '../../chat/chatModel';
import {
  currentPlanMeters,
  formatClockTime,
  formatCost,
  formatTokens,
  planAlert,
  shortWindow,
} from '../../chat/chatFormat';
import type {
  ChatConfigChoice,
  ChatConfigOption,
  ChatPlanMeter,
  ChatSelectOption,
  ChatUsage,
} from '../../chat/chatWire';
import { MenuButton, type MenuGroup } from '../../components/MenuButton';
import { isPrimaryPress } from '../../lib/pointer';
import { BrainIcon, ChevronIcon, ChipIcon, GearIcon, ShieldIcon } from './ChatIcons';
import { toastFailure } from './DockPanels';
import { useNow } from './useNow';

const CHIP_CATEGORIES = ['mode', 'model', 'thought_level'] as const;

type Tone = 'info' | 'danger' | 'warning' | 'muted';

/** The mode chip's colour hint, by what the mode id says about autonomy. */
function modeTone(value: string, name: string): Tone {
  const id = value.toLowerCase();
  if (id.includes('plan')) return 'info';
  if (id.includes('bypass') || id.includes('yolo')) return 'danger';
  if (id.includes('accept') || id.includes('auto')) return 'warning';
  // Junie's run-everything mode: its value is a bare "on", its name "Brave".
  if (name.toLowerCase().includes('brave')) return 'danger';
  return 'muted';
}

function selectGroups(
  option: ChatSelectOption,
  current: string,
  disabled: boolean,
  onPick: (value: string) => void,
): MenuGroup[] {
  const groups = new Map<string, ChatConfigChoice[]>();
  for (const choice of option.options) {
    const key = choice.group ?? '';
    const list = groups.get(key);
    if (list === undefined) groups.set(key, [choice]);
    else list.push(choice);
  }
  return [...groups.entries()].map(([group, choices]) => ({
    id: `${option.id}:${group}`,
    label: group === '' ? option.name : group,
    items: choices.map((choice) => ({
      id: choice.value,
      label: choice.name === '' ? choice.value : choice.name,
      description: choice.description ?? undefined,
      checked: choice.value === current,
      disabled,
      onSelect: () => {
        if (choice.value !== current) onPick(choice.value);
      },
    })),
  }));
}

interface ConfigChipsProps {
  model: ChatSessionModel;
  config: readonly ChatConfigOption[];
  overrides: Readonly<Record<string, string | boolean>>;
  live: boolean;
}

export const ConfigChips = memo(function ConfigChips({
  model,
  config,
  overrides,
  live,
}: ConfigChipsProps) {
  const chips: ChatSelectOption[] = [];
  for (const category of CHIP_CATEGORIES) {
    const option = config.find(
      (candidate): candidate is ChatSelectOption =>
        candidate.type === 'select' && candidate.category === category,
    );
    if (option !== undefined) chips.push(option);
  }
  const rest = config.filter((option) => !chips.includes(option as ChatSelectOption));
  if (chips.length === 0 && rest.length === 0) return null;

  const valueOf = (option: ChatConfigOption): string | boolean => overrides[option.id] ?? option.value;
  const set = (option: ChatConfigOption, value: string | boolean) => {
    void model.setConfig(option.id, value).then((result) => {
      toastFailure(result, `Could not change ${option.name === '' ? 'the setting' : option.name}`);
    });
  };

  const restGroups: MenuGroup[] = [];
  const toggles = rest.filter((option) => option.type === 'boolean');
  for (const option of rest) {
    if (option.type !== 'select') continue;
    restGroups.push(
      ...selectGroups(option, String(valueOf(option)), !live, (value) => {
        set(option, value);
      }),
    );
  }
  if (toggles.length > 0) {
    restGroups.push({
      id: 'toggles',
      label: 'Options',
      items: toggles.map((option) => {
        const on = valueOf(option) === true;
        return {
          id: option.id,
          label: option.name === '' ? option.id : option.name,
          description: option.description ?? undefined,
          checked: on,
          toggle: true,
          disabled: !live,
          onSelect: () => {
            set(option, !on);
          },
        };
      }),
    });
  }

  return (
    <div className="chat-chips" role="group" aria-label="Session settings">
      {chips.map((option) => {
        const current = String(valueOf(option));
        const choice = option.options.find((entry) => entry.value === current);
        const shown = choice?.name ?? current;
        const tone = option.category === 'mode' ? modeTone(current, shown) : 'muted';
        return (
          <MenuButton
            key={option.id}
            label={`${option.name === '' ? 'Setting' : option.name}: ${shown}`}
            className={`chat-chip chat-chip-${tone}`}
            menuClassName="chat-menu"
            placement="above"
            groups={selectGroups(option, current, !live, (value) => {
              set(option, value);
            })}
          >
            {option.category === 'mode' && <ShieldIcon />}
            {option.category === 'model' && <ChipIcon />}
            {option.category === 'thought_level' && <BrainIcon />}
            <span className="chat-chip-text">{shown}</span>
            <ChevronIcon />
          </MenuButton>
        );
      })}
      {restGroups.length > 0 && (
        <MenuButton
          label="More settings"
          className="chat-chip chat-chip-muted"
          menuClassName="chat-menu"
          placement="above"
          groups={restGroups}
        >
          <GearIcon />
        </MenuButton>
      )}
    </div>
  );
});

/** How often the plan limits are checked against their reset time. */
const PLAN_CLOCK_MS = 15_000;

/**
 * Context use in the top bar, with a chip next to it while a plan limit is close; hidden
 * until the agent reports the one or the other. The popover lists every plan limit.
 */
export function UsageIndicator({
  usage,
  planUsage,
}: {
  usage: ChatUsage | null;
  planUsage: readonly ChatPlanMeter[];
}) {
  const now = useNow(planUsage.length > 0, PLAN_CLOCK_MS);
  const meters = currentPlanMeters(planUsage, now);
  const alert = planAlert(meters);
  const context = usage !== null && usage.size > 0 ? usage : null;
  if (context === null && alert === null) return null;
  return <UsageButton context={context} alert={alert} meters={meters} now={now} />;
}

interface UsageButtonProps {
  context: ChatUsage | null;
  alert: ChatPlanMeter | null;
  meters: readonly ChatPlanMeter[];
  now: number;
}

function UsageButton({ context, alert, meters, now }: UsageButtonProps) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<CSSProperties>({});
  // A press on the trigger light-dismisses the popover before the click lands.
  const openAtPress = useRef(false);
  // The top bar scrolls sideways without a light dismiss; a scroll that does
  // not move the trigger keeps the popover open (as in MenuButton).
  useEffect(() => {
    if (!open) return;
    const onScroll = (event: Event): void => {
      const button = triggerRef.current;
      if (button === null) return;
      if (!(event.target instanceof Node) || !event.target.contains(button)) return;
      popoverRef.current?.hidePopover();
    };
    document.addEventListener('scroll', onScroll, { capture: true, passive: true });
    return () => {
      document.removeEventListener('scroll', onScroll, { capture: true });
    };
  }, [open]);
  const fraction = context === null ? 0 : Math.min(1, Math.max(0, context.used / context.size));
  const percent = Math.round(fraction * 100);
  const spoken = [
    ...(context === null ? [] : [`Context used: ${String(percent)}%`]),
    ...(alert === null ? [] : [`${alert.label}: ${String(alert.percent)}% used`]),
  ].join('. ');
  const tone = fraction >= 0.95 ? 'danger' : fraction >= 0.8 ? 'warning' : 'ok';
  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`button chat-usage chat-usage-${tone}`}
        aria-label={spoken}
        aria-expanded={open}
        title={alert === null ? 'Context used' : spoken}
        onPointerDown={(event) => {
          if (isPrimaryPress(event)) openAtPress.current = open;
        }}
        onPointerCancel={() => {
          openAtPress.current = false;
        }}
        onClick={() => {
          const popover = popoverRef.current;
          const wasOpen = openAtPress.current || open;
          openAtPress.current = false;
          if (popover === null) return;
          if (wasOpen) {
            if (open) popover.hidePopover();
            return;
          }
          const rect = triggerRef.current?.getBoundingClientRect();
          if (rect !== undefined) {
            const top = rect.bottom + 4;
            setPosition({
              top,
              right: Math.max(0, window.innerWidth - rect.right),
              maxHeight: `calc(100dvh - ${String(top + 8)}px)`,
            });
          }
          popover.showPopover();
        }}
        onKeyDown={() => {
          openAtPress.current = false;
        }}
      >
        {context !== null && (
          <span className="chat-usage-context" aria-hidden="true">
            <span className="chat-usage-meter">
              <span style={{ width: `${String(percent)}%` }} />
            </span>
            <span className="chat-usage-percent">{percent}%</span>
          </span>
        )}
        {alert !== null && (
          <span className={`chat-quota-chip chat-quota-chip-${alert.level}`} aria-hidden="true">
            {shortWindow(alert.window_minutes)} {alert.percent}%
          </span>
        )}
      </button>
      <div
        ref={popoverRef}
        popover="auto"
        className="chat-popover"
        style={position}
        onBeforeToggle={(event: ToggleEvent<HTMLDivElement>) => {
          setOpen(event.newState === 'open');
        }}
      >
        {context !== null && (
          <p>
            {formatTokens(context.used)} of {formatTokens(context.size)} tokens ({percent}%)
          </p>
        )}
        {context?.cost !== null && context?.cost !== undefined && (
          <p className="chat-popover-muted">≈ {formatCost(context.cost.amount, context.cost.currency)}</p>
        )}
        {meters.length > 0 && <PlanMeters meters={meters} now={now} />}
      </div>
    </>
  );
}

function PlanMeters({ meters, now }: { meters: readonly ChatPlanMeter[]; now: number }) {
  return (
    <div className="chat-quota">
      <p className="chat-popover-muted">Plan usage</p>
      <ul>
        {meters.map((meter, index) => {
          const reset = meter.resets_at === null ? null : formatClockTime(meter.resets_at, now);
          return (
            <li key={index} className={`chat-usage-${meter.level}`}>
              <span className="chat-quota-row">
                <span>{meter.label}</span>
                <span className="chat-quota-percent">{meter.percent}% used</span>
              </span>
              <span className="chat-usage-meter" aria-hidden="true">
                <span style={{ width: `${String(meter.percent)}%` }} />
              </span>
              {reset !== null && <span className="chat-popover-muted">Resets {reset}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
