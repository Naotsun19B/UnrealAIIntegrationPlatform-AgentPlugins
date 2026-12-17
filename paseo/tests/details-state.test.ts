import { beforeEach, describe, expect, it } from 'vitest';
import { detailsKey, isDetailsExpanded, resetDetailsState, toggleDetails } from '../client/details-state';

describe('details state', () => {
  beforeEach(() => {
    resetDetailsState();
  });

  it('follows the default until the user flips the row', () => {
    const key = detailsKey('agent-1', 'call-1');
    expect(isDetailsExpanded(key, false)).toBe(false);
    expect(isDetailsExpanded(key, true)).toBe(true);
  });

  it('flips from the default and keeps the choice', () => {
    const key = detailsKey('agent-1', 'call-1');
    expect(toggleDetails(key, false)).toBe(true);
    // The row is rendered again with the same default: the choice is still there.
    expect(isDetailsExpanded(key, false)).toBe(true);
    expect(toggleDetails(key, false)).toBe(false);
    expect(isDetailsExpanded(key, false)).toBe(false);
  });

  it('flips a row that is open by default to closed', () => {
    const key = detailsKey('agent-1', 'call-1');
    expect(toggleDetails(key, true)).toBe(false);
    expect(isDetailsExpanded(key, true)).toBe(false);
  });

  it('keeps rows of different agents with the same call id apart', () => {
    const forked = detailsKey('agent-2', 'call-1');
    const original = detailsKey('agent-1', 'call-1');
    expect(forked).not.toBe(original);
    toggleDetails(original, false);
    expect(isDetailsExpanded(forked, false)).toBe(false);
  });

  it('does not collide when an id contains the separator character', () => {
    expect(detailsKey('a,b', 'c')).not.toBe(detailsKey('a', 'b,c'));
    expect(detailsKey('a"', ',"b')).not.toBe(detailsKey('a', '",",b'));
    toggleDetails(detailsKey('a,b', 'c'), false);
    expect(isDetailsExpanded(detailsKey('a', 'b,c'), false)).toBe(false);
  });

  it('forgets every choice on reset', () => {
    const key = detailsKey('agent-1', 'call-1');
    toggleDetails(key, false);
    resetDetailsState();
    expect(isDetailsExpanded(key, false)).toBe(false);
  });
});
