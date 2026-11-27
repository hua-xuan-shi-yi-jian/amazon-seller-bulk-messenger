import { useEffect, useId, useRef, useState } from "react";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { open } from "@tauri-apps/plugin-dialog";

const iso = (day: Date) => [day.getFullYear(), day.getMonth() + 1, day.getDate()]
  .map((part) => String(part).padStart(2, "0")).join("-");
const firstOfMonth = (day: Date, offset = 0) => new Date(day.getFullYear(), day.getMonth() + offset, 1);
const rangeText = (first: string, last: string) => [first, last].filter(Boolean).join(" 至 ");

export function DateRange({ start, end, onChange, label = "订单日期范围" }: {
  start: string; end: string; onChange: (start: string, end: string) => void;
  label?: string;
}) {
  const id = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const [month, setMonth] = useState(() => firstOfMonth(new Date()));
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");

  function show() {
    setFirst(start);
    setLast(end);
    const selected = new Date(start + "T00:00:00");
    setMonth(firstOfMonth(Number.isNaN(selected.getTime()) ? new Date() : selected));
    dialog.current?.showModal();
  }
  function pick(day: string) {
    if (!first || last) {
      setFirst(day);
      setLast("");
    } else {
      setFirst(day < first ? day : first);
      setLast(day < first ? first : day);
    }
  }
  function calendar(view: Date) {
    const year = view.getFullYear();
    const index = view.getMonth();
    const offset = (view.getDay() + 6) % 7;
    const days = new Date(year, index + 1, 0).getDate();
    return <section key={iso(view)} className="calendar-month">
      <h3>{year} 年 {index + 1} 月</h3>
      <div className="days">
        {[..."一二三四五六日"].map((day) => <span key={day}>{day}</span>)}
        {Array.from({ length: offset }, (_, index) => <span key={-index - 1} />)}
        {Array.from({ length: days }, (_, index) => {
          const day = iso(new Date(year, view.getMonth(), index + 1));
          const edge = day === first || day === last;
          return <button type="button" key={day} aria-label={day} aria-pressed={edge}
            className={edge ? "edge" : first && day > first && day < last ? "in-range" : ""}
            onClick={() => pick(day)}>{index + 1}</button>;
        })}
      </div>
    </section>;
  }

  return <div className="date-field">
    <span id={`${id}-label`}>{label}</span>
    <button className="date-trigger" type="button" aria-haspopup="dialog" aria-labelledby={`${id}-label ${id}-value`} onClick={show}>
      <span id={`${id}-value`}>{rangeText(start, end) || "选择开始与结束日期"}</span><span aria-hidden="true">▾</span>
    </button>
    <dialog ref={dialog} className="date-dialog" aria-labelledby={`${id}-label`}>
      <div className="section-heading">
        <button type="button" aria-label="上个月" onClick={() => setMonth(firstOfMonth(month, -1))}>‹</button>
        <button type="button" onClick={() => setMonth(firstOfMonth(new Date()))}>本月</button>
        <button type="button" aria-label="下个月" onClick={() => setMonth(firstOfMonth(month, 1))}>›</button>
      </div>
      <div className="calendars">{calendar(month)}{calendar(firstOfMonth(month, 1))}</div>
      <div className="section-heading">
        <span className="muted" aria-live="polite">{rangeText(first, last) || "选择开始日期"}{first && !last && " · 选择结束日期"}</span>
        <div className="buttons">
          <button type="button" onClick={() => dialog.current?.close()}>取消</button>
          <button type="button" className="primary" disabled={!first || !last}
            onClick={() => { onChange(first, last); dialog.current?.close(); }}>应用日期</button>
        </div>
      </div>
    </dialog>
  </div>;
}

export function PdfDrop({ path, onChange, onError, active }: {
  path: string; onChange: (path: string) => void; onError: (message: string) => void; active: boolean;
}) {
  const zone = useRef<HTMLDivElement>(null);
  const callbacks = useRef({ onChange, onError });
  callbacks.current = { onChange, onError };
  const [hover, setHover] = useState(false);
  useEffect(() => {
    if (!active) return;
    let listening = true;
    const subscription = getCurrentWebview().onDragDropEvent(({ payload }) => {
      if (!listening) return;
      if (payload.type === "leave") { setHover(false); return; }
      const rect = zone.current?.getBoundingClientRect();
      const x = payload.position.x / window.devicePixelRatio;
      const y = payload.position.y / window.devicePixelRatio;
      const inside = !!rect && x >= rect.left && x < rect.right && y >= rect.top && y < rect.bottom;
      setHover(payload.type !== "drop" && inside);
      if (payload.type !== "drop" || !inside) return;
      if (payload.paths.length !== 1 || !/\.pdf$/i.test(payload.paths[0])) {
        callbacks.current.onError("请拖入一个 PDF 文件。");
        return;
      }
      callbacks.current.onError("");
      callbacks.current.onChange(payload.paths[0]);
    });
    void subscription.catch(() => undefined);
    return () => { listening = false; void subscription.then((unlisten) => unlisten(), () => undefined); };
  }, [active]);

  async function choose() {
    try {
      const selected = await open({ filters: [{ name: "PDF", extensions: ["pdf"] }] });
      if (typeof selected === "string") { onError(""); onChange(selected); }
    } catch (error) {
      onError(String(error));
    }
  }
  return <div className="attachment">
    <label id="pdf-label">说明书 PDF</label>
    <div ref={zone} className={"dropzone" + (hover ? " drag-over" : "")} aria-labelledby="pdf-label">
      <span className="drop-icon" aria-hidden="true">↓</span>
      <span title={path}>{path ? path.split(/[\\/]/).at(-1) : "拖入 PDF 文件"}</span>
      <button type="button" onClick={() => void choose()}>{path ? "更换文件" : "选择文件"}</button>
    </div>
  </div>;
}
