import { useLayoutEffect, useRef, useState } from "react";
import { ask } from "@tauri-apps/plugin-dialog";
import type { Message, Plan } from "./tauri";

export const sites = {
  "Amazon.com": "美国", "Amazon.ca": "加拿大", "Amazon.com.mx": "墨西哥",
  "Amazon.co.uk": "英国", "Amazon.de": "德国", "Amazon.fr": "法国", "Amazon.it": "意大利",
  "Amazon.es": "西班牙", "Amazon.nl": "荷兰", "Amazon.se": "瑞典", "Amazon.pl": "波兰",
  "Amazon.com.be": "比利时", "Amazon.ie": "爱尔兰", "Amazon.co.jp": "日本",
  "Amazon.com.au": "澳大利亚", "Amazon.in": "印度", "Amazon.sg": "新加坡",
  "Amazon.ae": "阿联酋", "Amazon.sa": "沙特阿拉伯", "Amazon.com.tr": "土耳其",
  "Amazon.eg": "埃及", "Amazon.com.br": "巴西",
};
const emptyPlan = (): Plan => ({ id: "", name: "", notes: "", messages: {} });

function cleanHtml(html: string) {
  const template = document.createElement("template");
  template.innerHTML = html;
  for (const element of template.content.querySelectorAll("*")) {
    if (["SCRIPT", "STYLE", "IFRAME", "OBJECT"].includes(element.tagName)) element.remove();
    else if (!["P", "DIV", "BR", "B", "STRONG", "I", "EM", "U"].includes(element.tagName)) {
      element.replaceWith(...element.childNodes);
    } else {
      for (const attribute of [...element.attributes]) element.removeAttribute(attribute.name);
    }
  }
  return template.innerHTML;
}

function editorText(parent: ParentNode): string {
  const lines: string[] = [];
  let inline: string | undefined;
  for (const child of parent.childNodes) {
    if (child instanceof HTMLElement && (child.tagName === "DIV" || child.tagName === "P")) {
      if (inline !== undefined) {
        lines.push(inline);
        inline = undefined;
      }
      const text = editorText(child);
      // Chromium inserts a placeholder line break in empty paragraphs.
      lines.push(!child.textContent && text === "\n" ? "" : text);
    } else {
      const text = child instanceof HTMLBRElement ? "\n"
        : child instanceof HTMLElement ? editorText(child) : child.textContent ?? "";
      inline = (inline ?? "") + text;
    }
  }
  if (inline !== undefined) lines.push(inline);
  return lines.join("\n");
}

function Editor({ value, onChange }: { value?: Message; onChange: (message: Message) => void }) {
  const field = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const editor = field.current!;
    if (value?.html) editor.innerHTML = cleanHtml(value.html);
    else editor.textContent = value?.text ?? "";
  // The parent remounts the editor when the site or plan changes.
  }, []);
  function update() {
    const editor = field.current!;
    onChange({ html: cleanHtml(editor.innerHTML), text: editorText(editor) });
  }
  return <div className="editor">
    <div className="editor-toolbar" aria-label="文本格式">
      {([["bold", "B", "加粗"], ["italic", "I", "斜体"], ["underline", "U", "下划线"]] as const)
        .map(([command, mark, label]) => <button key={command} type="button" className={command}
          aria-label={label} title={label} onMouseDown={(event) => event.preventDefault()}
          onClick={() => { field.current?.focus(); document.execCommand(command); update(); }}>{mark}</button>)}
    </div>
    <div ref={field} className="message-editor" contentEditable role="textbox" aria-label="站点回访消息"
      aria-multiline="true" suppressContentEditableWarning onInput={update}
      onPaste={(event) => { event.preventDefault(); document.execCommand("insertText", false, event.clipboardData.getData("text/plain")); update(); }} />
  </div>;
}

export function Templates({ plans, save, busy }: { plans: Plan[]; save: (plans: Plan[]) => Promise<boolean>; busy: boolean }) {
  const [draft, setDraft] = useState<Plan>(emptyPlan);
  const [selectedSite, setSite] = useState("Amazon.com");
  const [revision, setRevision] = useState(0);
  const [notice, setNotice] = useState("");
  const original = plans.find((item) => item.id === draft.id);
  const changed = JSON.stringify(draft) !== JSON.stringify(original ?? emptyPlan());
  const edit = (plan: Plan) => {
    setDraft(plan);
    setSite("Amazon.com");
    setRevision((value) => value + 1);
    setNotice("");
  };
  const switchPlan = async (plan: Plan) => {
    if (!changed || await ask("放弃当前方案的未保存修改？")) edit(plan);
  };
  async function persist() {
    const name = draft.name.trim();
    const messages = Object.fromEntries(Object.entries(draft.messages).filter(([, message]) => message.text.trim()));
    if (!name || plans.some((plan) => plan.id !== draft.id && plan.name === name)) {
      setNotice("请输入未被使用的方案名称。");
      return;
    }
    if (!Object.keys(messages).length) { setNotice("请填写至少一个站点的回访消息。"); return; }
    const plan = { ...draft, name, messages, id: draft.id || crypto.randomUUID() };
    if (await save(original ? plans.map((item) => item.id === plan.id ? plan : item) : [...plans, plan])) {
      setDraft(plan);
      setNotice(`已保存 · ${Object.keys(messages).length} 个站点`);
    }
  }
  async function remove() {
    if (original && await ask(`删除「${original.name}」？引用它的任务需要重新选择回访方案。`, { kind: "warning" }) &&
      await save(plans.filter((item) => item.id !== original.id))) edit(emptyPlan());
  }
  const site = selectedSite.toLowerCase();
  return <section className="templates section-band">
    <div className="inline-actions">
      <label>已保存方案<select aria-label="已保存方案" value={draft.id} onChange={(event) => {
        const plan = plans.find((item) => item.id === event.target.value);
        void switchPlan(plan ?? emptyPlan());
      }}>
        <option value="">新方案</option>
        {plans.map((plan) => <option key={plan.id} value={plan.id}>{plan.name}</option>)}
      </select></label>
      <button type="button" disabled={busy} onClick={() => void switchPlan(emptyPlan())}>新建</button>
      <button type="button" className="danger" disabled={busy || !original} onClick={() => void remove()}>删除</button>
    </div>
    <div className="pair">
      <label>方案名称<input value={draft.name} maxLength={120} onChange={(event) => setDraft({ ...draft, name: event.target.value })} /></label>
      <label>备注<input value={draft.notes} onChange={(event) => setDraft({ ...draft, notes: event.target.value })} /></label>
    </div>
    <label className="site-field">站点<select aria-label="站点" value={selectedSite} onChange={(event) => setSite(event.target.value)}>
      {Object.entries(sites).map(([domain, name]) => <option value={domain} key={domain}>
        {name} · {domain}{draft.messages[domain.toLowerCase()]?.text.trim() ? " ●" : ""}
      </option>)}
    </select></label>
    <Editor key={`${revision}:${site}`} value={draft.messages[site]} onChange={(message) =>
      setDraft((value) => ({ ...value, messages: { ...value.messages, [site]: message } }))} />
    <div className="section-heading">
      <span role="status" className="muted">{notice}</span>
      <button type="button" className="primary" disabled={busy} onClick={() => void persist()}>保存方案</button>
    </div>
  </section>;
}
