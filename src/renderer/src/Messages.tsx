import { useEffect, useId, useState } from "react";
import { api, type FollowupMessage, type FollowupMessages } from "./tauri";

const orderKey = (order: FollowupMessage) => JSON.stringify([order.ledgerKey, order.orderId]);

function FollowupSection({ title, orders, pending, running, marking, leaving, onComplete }: {
  title: string;
  orders: FollowupMessage[];
  pending?: boolean;
  running?: boolean;
  marking?: string;
  leaving?: string;
  onComplete?: (order: FollowupMessage) => void;
}) {
  const id = useId();
  const [open, setOpen] = useState(!!pending);

  return <section className="section-band followup-section" data-pending={pending || undefined} aria-labelledby={`${id}-toggle`}>
    <h2><button type="button" id={`${id}-toggle`} className="quiet followup-toggle"
      aria-expanded={open} aria-controls={`${id}-list`} onClick={() => setOpen(!open)}>
      <span>{title} <span className="muted">{orders.length}</span></span>
      <span className="followup-caret" aria-hidden="true">▾</span>
    </button></h2>
    <div id={`${id}-list`} className="followup-content" data-open={open} inert={!open}>
      <div className="followup-clip">
        {!orders.length ? <p className="muted">暂无{title}订单。</p> :
          <>
            {running && pending && <p className="muted">任务结束后可标记已处理。</p>}
            <div aria-hidden="true" className="followup-columns followup-labels">
              <span /><span>订单号</span>{pending && <span>执行店铺 / 站点</span>}
              <span>{pending ? "记录时间" : "完成时间"}</span>
            </div>
            <ul className="followup-orders" aria-label={`${title}订单`}>
              {orders.map((order) => {
                const key = orderKey(order);
                const time = pending ? order.recordedAt : order.completedAt;
                return <li className="followup-order" key={key} data-leaving={key === leaving}
                  aria-hidden={key === leaving || undefined}>
                  <div className="followup-clip">
                    <div className="followup-columns followup-row">
                      {onComplete ?
                        <input type="checkbox" className="followup-complete"
                          aria-label={`标记订单 ${order.orderId} 已处理`}
                          checked={marking === key} disabled={running || !!marking}
                          onChange={() => onComplete(order)} /> :
                        <span className="followup-done" aria-hidden="true">✓</span>}
                      <code>{order.orderId}</code>
                      {pending && <span className="followup-store">
                        <span>{order.storeName ?? "店铺未记录"}</span>
                        <small className="muted">{order.salesChannel ?? "站点未记录"}</small>
                      </span>}
                      <span>{time === null ? "未记录" : new Date(time * 1000).toLocaleString("zh-CN")}</span>
                    </div>
                  </div>
                </li>;
              })}
            </ul>
          </>}
      </div>
    </div>
  </section>;
}

export function Messages({ running }: { running: boolean }) {
  const [messages, setMessages] = useState<FollowupMessages>();
  const [error, setError] = useState("");
  const [marking, setMarking] = useState<string>();
  const [completed, setCompleted] = useState<FollowupMessage>();

  useEffect(() => {
    let current = true;
    void api.followupMessages().then(
      (items) => {
        if (!current) return;
        setMessages(items);
        setError("");
      },
      (reason: unknown) => { if (current) setError(String(reason)); },
    );
    return () => { current = false; };
  }, [running]);

  useEffect(() => {
    if (!completed) return;
    const key = orderKey(completed);
    const duration = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 300;
    const timer = window.setTimeout(() => {
      setMessages((current) => current && ({
        pending: current.pending.filter((order) => orderKey(order) !== key),
        completed: [completed, ...current.completed.filter((order) => orderKey(order) !== key)],
      }));
      setMarking(undefined);
      setCompleted(undefined);
    }, duration);
    return () => window.clearTimeout(timer);
  }, [completed]);

  async function complete(order: FollowupMessage) {
    setMarking(orderKey(order));
    setError("");
    try {
      setCompleted(await api.completeFollowup(order.ledgerKey, order.orderId));
    } catch (reason) {
      setMarking(undefined);
      setError(String(reason));
    }
  }

  return <div className="messages-page">
    {error && <p className="error" role="alert">{error}</p>}
    {messages ? <>
      <FollowupSection title="待处理" orders={messages.pending} pending running={running}
        marking={marking} leaving={completed && orderKey(completed)}
        onComplete={(order) => void complete(order)} />
      <FollowupSection title="已处理" orders={messages.completed} />
    </> : !error && <p className="muted" role="status">正在读取订单…</p>}
  </div>;
}
