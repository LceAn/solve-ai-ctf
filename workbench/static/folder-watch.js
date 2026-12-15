/* 目录监听（R210）：比赛/ 下出现新的「分类/题目」目录时，页面不刷新也能发现。
 *
 * 这里只放纯逻辑、不碰 DOM——app.js 负责接线（定时器 / 回到页面触发 / 渲染），
 * test_folder_watch.mjs 在 Node 里直接跑。
 * 仍然点一下横幅才写数据：复制到一半的题目目录不会被自动导入。 */

// 比赛下拉：已初始化 / 未初始化分组（R59-G3），末尾恒有「新建比赛」
export function compSelectHtml(competitions, esc) {
  const list = competitions || [];
  const conf = list.filter((c) => c.configured);
  const unconf = list.filter((c) => !c.configured);
  return (conf.length ? `<optgroup label="已初始化">${conf.map((c) =>
    `<option value="${esc(c.dir)}">${esc(c.name)}</option>`).join("")}</optgroup>` : "")
    + (unconf.length ? `<optgroup label="未初始化">${unconf.map((c) =>
      `<option value="${esc(c.dir)}">${esc(c.name)}</option>`).join("")}</optgroup>` : "")
    + (list.length ? "" : "<option value=''>（比赛/ 目录为空）</option>")
    + `<optgroup label="操作"><option value="__new__">＋ 新建比赛…</option></optgroup>`;
}

// 比赛列表的指纹：目录集合、初始化状态、显示名任一变化即不同
export function listSignature(competitions) {
  return (competitions || [])
    .map((c) => `${c.dir}\u0001${c.configured ? 1 : 0}\u0001${c.name}`).join("\u0002");
}

/** 跑一轮监听。
 *  fetchAll     → () => Promise<[比赛列表响应, 可导入目录响应]>
 *  current      → () => 当前已知的比赛列表
 *  onChange     → 列表指纹变化时回调（新比赛目录出现 / 初始化状态变了）
 *  onImportable → 每轮都回调，拿到「尚未导入的目录」列表去画横幅
 */
export async function runFolderWatchPoll({ fetchAll, current, onChange, onImportable }) {
  const [list, found] = await fetchAll();
  const competitions = (list && list.competitions) || [];
  if (listSignature(competitions) !== listSignature(current())) onChange(competitions);
  await onImportable((found && found.importable) || []);
  return competitions;
}
