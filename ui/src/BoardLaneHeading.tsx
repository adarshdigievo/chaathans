const laneTones: Record<string, string> = {
  active: "active", running: "active", queued: "active", starting: "active", cancelling: "active",
  attention: "attention", waiting: "attention", blocked: "attention",
  completed: "complete", failed: "error",
};

export function BoardLaneHeading({ status, label, count }: { status: string; label?: string; count: number }) {
  const words = status.replace(/[_-]+/g, " ");
  return <h3>
    <span className="lane-title">
      {count > 0 && laneTones[status] && <i className="lane-dot" data-status={laneTones[status]} aria-hidden="true" />}
      {label ?? words.charAt(0).toUpperCase() + words.slice(1)}
    </span>
    <small>{count}</small>
  </h3>;
}
