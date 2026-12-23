export default function ({parentElement, data, setTriggerValue}) {
  const section = parentElement.querySelector('section');
  const dialog = parentElement.querySelector('dialog');
  const {tree, preview, question} = data;
  function add(parent, tag, text, cls) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    parent.append(el);
    return el;
  }
  section.replaceChildren();
  add(section,'div','Conceptual Lineage','title');
  add(section,'div','Where does this question come from?','sub');
  const trail = add(section,'ol');
  for (const term of preview) add(trail,'li',term);
  const open = add(section,'button','Explore full map ↗');
  open.onclick = () => {
    if (tree) dialog.showModal();
    else {
      open.disabled = true;
      open.textContent = 'Tracing concepts…';
      setTriggerValue('explore',true);
    }
  };
  if (!tree) return;
  dialog.replaceChildren();
  const header = add(dialog,'header');
  add(header,'div','Conceptual Lineage','title');
  const close = add(header,'button','×');
  close.setAttribute('aria-label','Close map');
  close.onclick = () => dialog.close();
  const map = add(dialog,'div',null,'map');
  add(map,'div','Select any term for an example.','sub');
  function node(parent, item) {
    const detail = add(parent,'details');
    const summary = add(detail,'summary',item.term);
    add(summary,'span',item.meaning);
    add(detail,'div',item.example,'example');
  }
  for (const item of tree.roots) node(map,item);
  const paths = add(map,'div',null,tree.branches.length === 2 ? 'pair' : 'single');
  for (const branch of tree.branches) {
    const path = add(paths,'div');
    for (const item of branch) node(path,item);
  }
  node(map,tree.connection);
  add(map,'div',question,'question');
  if (data.show && !dialog.open) dialog.showModal();
}
