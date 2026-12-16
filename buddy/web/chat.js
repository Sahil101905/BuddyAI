const chatState = {
  id: localStorage.getItem('buddy.conversation') || crypto.randomUUID(),
  lastView: '', pending: null, configured: false, refreshing: false,
  recorder: null, stream: null, timer: null, spoken: new Set(),
  sending: false, micStarting: false, transcribing: false, outgoing: null
};
localStorage.setItem('buddy.conversation', chatState.id);

function chatControls() {
  $('chat-send').disabled = !token || !chatState.configured || !!chatState.pending ||
    chatState.sending || chatState.micStarting || chatState.transcribing || !!chatState.recorder;
  $('record').disabled = !token || !chatState.configured || !!chatState.pending ||
    chatState.sending || chatState.micStarting || chatState.transcribing ||
    !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined';
  $('cancel-turn').hidden = !chatState.pending;
}

function speakReply(text, id) {
  if (!$('speak').checked || chatState.spoken.has(id) || !('speechSynthesis' in window)) return;
  const voice = speechSynthesis.getVoices().find(item => item.localService && item.lang.startsWith('en'));
  if (!voice) {
    $('chat-notice').textContent = 'No local English voice is available. Text replies still work.';
    return;
  }
  chatState.spoken.add(id);
  speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text.slice(0, 4000));
  utterance.voice = voice;
  speechSynthesis.speak(utterance);
}

async function refreshConversation() {
  if (!token || chatState.refreshing) return;
  chatState.refreshing = true;
  try {
    const settings = await api('/v1/model');
    chatState.configured = settings.configured;
    $('model-status').textContent = settings.configured ? `Ready · ${settings.model}` :
      `${settings.model} · Add your API key to the local .env file to enable conversation.`;
    const {messages} = await api(`/v1/conversations/${encodeURIComponent(chatState.id)}`);
    const view = JSON.stringify(messages);
    if (view !== chatState.lastView) {
      chatState.lastView = view;
      $('conversation').replaceChildren();
      if (!messages.length) $('conversation').append(element('p', 'Say hello, check a project, or ask Buddy to open a configured app.'));
      for (const message of messages) {
        const bubble = element('article', undefined, `bubble ${message.role}`);
        bubble.append(element('strong', message.role === 'user' ? 'You' : 'Buddy'), element('p', message.content));
        if (message.role === 'user' && ['failed', 'cancelled'].includes(message.status)) {
          bubble.append(element('p', message.error || 'Reply cancelled.', 'error'));
        }
        $('conversation').append(bubble);
      }
      $('conversation').scrollTop = $('conversation').scrollHeight;
    }
    if (!chatState.pending) {
      chatState.pending = messages.find(message => message.role === 'user' &&
        ['queued', 'running'].includes(message.status))?.task_id || null;
    }
    if (chatState.pending) {
      const task = await api(`/v1/tasks/${chatState.pending}`);
      if (['completed', 'failed', 'cancelled'].includes(task.status)) {
        $('chat-notice').textContent = task.status === 'completed' ?
          `Reply ready · ${(task.result.elapsed_ms / 1000).toFixed(1)} seconds. Action receipts appear in task history.` :
          task.error || 'Reply cancelled. Already launched applications remain open.';
        if (task.status === 'completed') speakReply(task.result.text, task.id);
        chatState.pending = null;
      } else {
        $('chat-notice').textContent = task.status === 'queued' ? 'Your message is queued.' : 'Buddy is working…';
      }
    }
  } catch (error) { $('chat-notice').textContent = error.message; }
  finally { chatState.refreshing = false; chatControls(); }
}

window.addEventListener('buddy-connected', () => {
  chatState.lastView = '';
  refreshConversation();
});

$('chat-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (chatState.pending || chatState.sending || chatState.transcribing || chatState.recorder || !chatState.configured || !token) return;
  const text = $('chat-message').value.trim();
  if (!text) return;
  chatState.sending = true;
  chatControls();
  if (!chatState.outgoing || chatState.outgoing.text !== text || chatState.outgoing.id !== chatState.id) {
    chatState.outgoing = {requestId: crypto.randomUUID(), text, id: chatState.id};
  }
  try {
    const task = await api('/v1/tasks', 'POST', {
      protocol_version: 1, request_id: chatState.outgoing.requestId, device_id: 'desktop-conversation',
      action: 'conversation.reply', payload: {conversation_id: chatState.id, text}
    });
    chatState.pending = task.id;
    chatState.outgoing = null;
    $('chat-message').value = '';
    await refreshConversation();
  } catch (error) { $('chat-notice').textContent = error.message; }
  finally { chatState.sending = false; chatControls(); }
});

$('cancel-turn').addEventListener('click', async () => {
  if (!chatState.pending) return;
  try {
    await api(`/v1/tasks/${chatState.pending}/cancel`, 'POST');
    if ('speechSynthesis' in window) speechSynthesis.cancel();
    await refreshConversation();
  } catch (error) { $('chat-notice').textContent = error.message; }
});

$('new-conversation').addEventListener('click', () => {
  if (chatState.pending || chatState.recorder || chatState.micStarting || chatState.transcribing || chatState.sending) {
    $('chat-notice').textContent = 'Finish or cancel the current reply or recording first.';
    return;
  }
  chatState.id = crypto.randomUUID();
  localStorage.setItem('buddy.conversation', chatState.id);
  chatState.lastView = '';
  $('chat-notice').textContent = 'New conversation started. Older conversations remain in local task storage.';
  refreshConversation();
});

$('record').addEventListener('click', async () => {
  if (chatState.recorder) { chatState.recorder.stop(); return; }
  if (chatState.micStarting || chatState.transcribing) return;
  chatState.micStarting = true;
  chatControls();
  try {
    chatState.stream = await navigator.mediaDevices.getUserMedia({audio: true});
    const mime = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/ogg;codecs=opus'].find(type => MediaRecorder.isTypeSupported(type));
    const recorder = new MediaRecorder(chatState.stream, mime ? {mimeType: mime} : {});
    chatState.recorder = recorder;
    const chunks = [];
    recorder.addEventListener('dataavailable', event => { if (event.data.size) chunks.push(event.data); });
    recorder.addEventListener('stop', async () => {
      clearTimeout(chatState.timer);
      chatState.stream.getTracks().forEach(track => track.stop());
      chatState.stream = null;
      chatState.recorder = null;
      chatState.transcribing = true;
      $('record').textContent = 'Record voice';
      $('record').disabled = true;
      $('chat-notice').textContent = 'Transcribing your recording…';
      try {
        const response = await fetch('/v1/transcriptions', {method: 'POST',
          headers: {Authorization: `Bearer ${token}`, 'Content-Type': recorder.mimeType},
          body: new Blob(chunks, {type: recorder.mimeType})});
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || 'Transcription failed.');
        $('chat-message').value = result.text;
        $('chat-notice').textContent = 'Review your transcript, then press Send.';
      } catch (error) { $('chat-notice').textContent = error.message; }
      finally { chatState.transcribing = false; chatControls(); }
    });
    recorder.start();
    chatState.micStarting = false;
    chatControls();
    $('record').textContent = 'Stop recording';
    $('chat-notice').textContent = 'Recording… Stop when finished (maximum 60 seconds).';
    chatState.timer = setTimeout(() => { if (recorder.state === 'recording') recorder.stop(); }, 60000);
  } catch (error) {
    chatState.stream?.getTracks().forEach(track => track.stop());
    chatState.stream = null;
    chatState.recorder = null;
    chatState.micStarting = false;
    $('chat-notice').textContent = `Could not record audio: ${error.message}`;
    chatControls();
  }
});

window.addEventListener('beforeunload', () => {
  chatState.stream?.getTracks().forEach(track => track.stop());
  if ('speechSynthesis' in window) speechSynthesis.cancel();
});
