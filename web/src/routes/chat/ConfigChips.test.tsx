import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ChatPlanMeter } from '../../chat/chatWire';
import { UsageIndicator } from './ConfigChips';

const NOW = Date.parse('2026-11-07T12:00:00Z');

function meter(label: string, minutes: number, percent: number, level: ChatPlanMeter['level'], resetsIn: number) {
  return {
    label,
    percent,
    window_minutes: minutes,
    level,
    resets_at: new Date(NOW + resetsIn * 1000).toISOString(),
  };
}

beforeEach(() => {
  vi.useFakeTimers({ now: NOW });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('UsageIndicator — plan limits', () => {
  it('warns about the fullest limit that has not reset yet, without any new data', () => {
    render(
      <UsageIndicator
        usage={null}
        planUsage={[
          meter('Weekly limit', 10080, 85, 'warning', 60),
          meter('5-hour limit', 300, 97, 'danger', 20),
          meter('Opus weekly', 10080, 12, 'ok', 600),
        ]}
      />,
    );
    expect(screen.getByRole('button', { name: '5-hour limit: 97% used' })).toHaveTextContent('5h 97%');

    act(() => {
      vi.advanceTimersByTime(30_000);
    });
    expect(screen.getByRole('button', { name: 'Weekly limit: 85% used' })).toHaveTextContent('7d 85%');
    expect(screen.queryByText('5-hour limit')).not.toBeInTheDocument();
    expect(screen.getByText('Opus weekly')).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(45_000);
    });
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('shows the context use alone while no limit is close', () => {
    render(
      <UsageIndicator
        usage={{ used: 53_000, size: 200_000, cost: null }}
        planUsage={[meter('5-hour limit', 300, 42, 'ok', 600)]}
      />,
    );

    expect(screen.getByRole('button', { name: 'Context used: 27%' })).toHaveTextContent(/^27%$/);
    expect(screen.getByText('5-hour limit')).toBeInTheDocument();
  });

  it('stays open while its own list or the conversation scrolls and closes when the page scrolls underneath it', () => {
    render(
      <>
        <div role="region" aria-label="Conversation" />
        <UsageIndicator usage={null} planUsage={[meter('5-hour limit', 300, 91, 'warning', 600)]} />
      </>,
    );
    const trigger = screen.getByRole('button');
    fireEvent.click(trigger);
    const popover = document.querySelector('[popover]');
    if (popover === null) throw new Error('no popover');

    fireEvent.scroll(popover);
    fireEvent.scroll(screen.getByRole('region'));
    expect(trigger).toHaveAttribute('aria-expanded', 'true');

    fireEvent.scroll(document.body);
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
  });

  it('comes back closed and opens with one click after a reset took it away while open', () => {
    const planUsage = [meter('5-hour limit', 300, 91, 'warning', 20)];
    const { rerender } = render(<UsageIndicator usage={null} planUsage={planUsage} />);
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true');
    act(() => {
      vi.advanceTimersByTime(30_000);
    });
    expect(screen.queryByRole('button')).not.toBeInTheDocument();

    rerender(<UsageIndicator usage={{ used: 53_000, size: 200_000, cost: null }} planUsage={planUsage} />);

    const trigger = screen.getByRole('button', { name: 'Context used: 27%' });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
  });
});
