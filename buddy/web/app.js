let token = '';
let refreshing = false;
let lastView = '';
const $ = id => document.getElementById(id);

async function api(path, method = 'GET', body) {
  const response = await fetch(path, {
    method,
    headers: {Authorization: `Bearer ${token}`, ...(body ? {'Content-Type': 'application/json'} : {})},
    ...(body ? {body: JSON.stringify(body)} : {})
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Request failed.');
  return data;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function refresh() {
  if (!token || refreshing) return;
  refreshing = true;
  try {
    const {tasks} = await api('/v1/tasks');
    $('connection').textContent = 'Connected';
    $('submit').disabled = false;
    const view = JSON.stringify(tasks);
    if (view !== lastView) {
      lastView = view;
      $('tasks').replaceChildren();
      if (!tasks.length) $('tasks').append(element('p', 'No tasks yet. Start one above.'));
      for (const task of tasks) {
        const card = element('article', undefined, 'task');
        const row = element('div', undefined, 'row');
        row.append(element('h3', task.action), element('span', task.status, `badge ${task.status}`));
        card.append(row, element('p', `${task.device_id} · ${new Date(task.created_at).toLocaleString()}`, 'muted'));
        card.append(element('p', `Task ${task.id}`, 'task-id'));
        if (task.result !== null) card.append(element('pre', JSON.stringify(task.result, null, 2)));
        if (task.error) card.append(element('p', task.error, 'error'));
        if (['queued', 'running'].includes(task.status)) {
          const cancel = element('button', 'Cancel task', 'secondary');
          cancel.addEventListener('click', async () => {
            try {
              await api(`/v1/tasks/${task.id}/cancel`, 'POST');
              $('notice').textContent = 'Cancelled. A running read-only Git command may still finish in the background.';
              await refresh();
            } catch (error) { $('notice').textContent = error.message; }
          });
          card.append(cancel);
        }
        $('tasks').append(card);
      }
    }
  } catch (error) {
    $('connection').textContent = 'Disconnected';
    $('submit').disabled = true;
    $('notice').textContent = error.message;
  } finally { refreshing = false; }
}

$('connect').addEventListener('submit', async event => {
  event.preventDefault();
  token = $('token').value.trim();
  try {
    const {projects} = await api('/v1/projects');
    $('project').replaceChildren(...projects.map(name => {
      const option = element('option', name); option.value = name; return option;
    }));
    $('token').value = '';
    $('notice').textContent = 'Connected. Task history is shared across clients using this core.';
    window.dispatchEvent(new Event('buddy-connected'));
    lastView = '';
    await refresh();
  } catch (error) {
    token = '';
    $('submit').disabled = true;
    $('connection').textContent = 'Disconnected';
    $('notice').textContent = error.message;
  }
});

$('action').addEventListener('change', () => {
  const project = $('action').value === 'project.status';
  $('project-field').hidden = !project;
  $('message-field').hidden = project;
});

$('request').addEventListener('submit', async event => {
  event.preventDefault();
  const action = $('action').value;
  if (action === 'project.status' && !$('project').value) {
    $('notice').textContent = 'Configure a repository with --projects before using this action.';
    return;
  }
  $('submit').disabled = true;
  try {
    const task = await api('/v1/tasks', 'POST', {
      protocol_version: 1, request_id: crypto.randomUUID(), device_id: 'desktop-dashboard', action,
      payload: action === 'demo.echo' ? {text: $('message').value} : {project: $('project').value}
    });
    $('notice').textContent = `Task ${task.id} accepted.`;
    await refresh();
  } catch (error) { $('notice').textContent = error.message; }
  finally { $('submit').disabled = !token; }
});

setInterval(async () => {
  await refresh();
  if (typeof refreshConversation === 'function') await refreshConversation();
}, 1000);
