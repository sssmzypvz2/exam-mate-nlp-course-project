// Repeated reads may fail or take longer than the interval. Neither condition
// should stop future reads or create another concurrent background request.
export function startPolling(task: () => Promise<unknown>, eligible: () => boolean, interval = 5000) {
  let stopped = false;
  let running = false;
  const timer = setInterval(async () => {
    if (stopped || running || !eligible()) return;
    running = true;
    try {await task();} catch { /* The reader owns the visible error. A later tick retries. */ }
    finally {running = false;}
  }, interval);
  return () => {stopped = true; clearInterval(timer);};
}
