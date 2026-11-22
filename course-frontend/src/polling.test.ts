import { afterEach, describe, expect, it, vi } from 'vitest';
import { startPolling } from './polling';
afterEach(() => vi.useRealTimers());
describe('background course refresh', () => {
  it('allows a slow response to finish without overlapping or aborting it every five seconds', async () => {
    vi.useFakeTimers(); let resolve!: () => void;
    const read = vi.fn().mockImplementationOnce(() => new Promise<void>(done => {resolve = done;})).mockResolvedValue(undefined);
    const stop = startPolling(read, () => true);
    await vi.advanceTimersByTimeAsync(25000); expect(read).toHaveBeenCalledTimes(1);
    resolve(); await Promise.resolve();
    await vi.advanceTimersByTimeAsync(5000); expect(read).toHaveBeenCalledTimes(2); stop();
  });
  it('retries after a transient read failure instead of freezing until a manual refresh', async () => {
    vi.useFakeTimers(); const read = vi.fn().mockRejectedValueOnce(new Error('temporary network failure')).mockResolvedValue(undefined);
    const stop = startPolling(read, () => true);
    await vi.advanceTimersByTimeAsync(5000); expect(read).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5000); expect(read).toHaveBeenCalledTimes(2); stop();
  });
  it('pauses during mutations or hidden pages and stops when leaving the course', async () => {
    vi.useFakeTimers(); let visible = false; const read = vi.fn().mockResolvedValue(undefined);
    const stop = startPolling(read, () => visible);
    await vi.advanceTimersByTimeAsync(10000); expect(read).not.toHaveBeenCalled();
    visible = true; await vi.advanceTimersByTimeAsync(5000); expect(read).toHaveBeenCalledTimes(1);
    stop(); await vi.advanceTimersByTimeAsync(10000); expect(read).toHaveBeenCalledTimes(1);
  });
});
