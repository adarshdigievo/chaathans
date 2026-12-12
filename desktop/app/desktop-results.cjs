// Retry reporting a completed desktop action without performing it a second time.
function desktopResults(post, endpoint) {
  const pending = new Map();

  async function deliver(id, receipt, retry) {
    if (receipt.sending) return;
    receipt.sending = true;
    try {
      if (retry && (Date.now() >= receipt.expires ||
        !(await post(endpoint(id) + '/active', {started:false})).active)) {
        pending.delete(id);
        return;
      }
      await post(endpoint(id) + '/result', receipt.result);
      pending.delete(id);
    } catch {
      // A lost response can mean the host already accepted the result.
      // The next poll checks the request before sending the receipt again.
    } finally {
      receipt.sending = false;
    }
  }
  return {
    send(job, result) {
      const receipt = {result, expires:job.expires_at * 1000, sending:false};
      pending.set(job.id, receipt);
      return deliver(job.id, receipt, false);
    },
    retry() {
      return Promise.all(Array.from(pending, ([id, receipt]) => deliver(id, receipt, true)));
    },
  };
}

module.exports = {desktopResults};
