/** Shared by the conversation and approval inbox. Values belong to the host. */
export const PROMPT_VIEWS = String.raw`
function promptCard(prompt, inputId) {
  var html = '<div class="card picker" data-request="' + esc(prompt.id) + '"><h4>' + esc(prompt.message) + '</h4>';
  var items = prompt.items || [];
  if (!items.length && !prompt.secret) {
    // Older hosts pass numbered rows or plain strings.
    items = (prompt.choices || []).map(function (label) {
      var number = /^\s*(\d+)\s*[.)]\s?/.exec(label);
      return { value: number ? number[1] : label, label: label };
    });
  }
  if (prompt.secret) html += '<div class="why">输入已隐藏 · Enter 确认</div>';
  else if (items.length) {
    if (items.length > 7) html += '<input class="filter" type="search" autocomplete="off" id="' +
      inputId + 'Filter" aria-label="筛选选项" placeholder="搜索名称或说明">';
    html += '<div class="options">';
    items.forEach(function (item) {
      var detail = item.detail && item.detail !== item.label ? '<small>' + esc(item.detail) + '</small>' : '';
      html += '<button data-prompt="' + esc(item.value) + '">' +
        (prompt.items && prompt.items.length ? '<kbd>' + esc(item.value) + '</kbd>' : '') +
        '<span>' + esc(item.label) + detail + '</span>' +
        (item.current ? '<b>当前</b>' : item.value === prompt.default ? '<b>默认</b>' : '') + '</button>';
    });
    html += '</div>';
    if (items.length > 7) html += '<div id="' + inputId + 'Empty" hidden>没有匹配项，请更换关键词。</div>';
  }
  var placeholder = prompt.secret ? '敏感输入' : prompt.default ? '默认 ' + prompt.default : items.length ? '或直接输入选项' : '输入回答';
  html += '<div class="btns"><input aria-label="回答问题" autocomplete="off" id="' + inputId + '" placeholder="' +
    esc(placeholder) + '" type="' + (prompt.secret ? 'password' : 'text') + '">';
  return html + '<button id="' + inputId + 'Send" class="primary">提交</button></div></div>';
}

function bindPrompt(root, inputId, prompt) {
  function answer(value) {
    if (!state.prompt || state.prompt.id !== prompt.id) return;
    act({ action: 'prompt', requestId: prompt.id, value: value });
  }
  var choices = root.querySelectorAll('button[data-prompt]');
  choices.forEach(function (choice) {
    choice.onclick = function () { answer(choice.getAttribute('data-prompt')); };
  });
  var current = root.querySelectorAll('.options button b')[0]?.parentElement;
  if (current && current.parentElement) {
    var list = current.parentElement;
    list.scrollTop = current.getBoundingClientRect().top - list.getBoundingClientRect().top -
      (list.clientHeight - current.offsetHeight) / 2;
  }
  if (!prompt.secret && (prompt.items?.length || prompt.choices?.length || 0) > 7) {
    var filter = $(inputId + 'Filter');
    filter.addEventListener('input', function () {
      var needle = filter.value.trim().toLowerCase(), matches = 0;
      choices.forEach(function (choice) {
        choice.hidden = !choice.textContent.toLowerCase().includes(needle);
        if (!choice.hidden) matches++;
      });
      $(inputId + 'Empty').hidden = matches > 0;
    });
  }
  var input = $(inputId);
  $(inputId + 'Send').onclick = function () { answer(input.value); };
  input.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      answer(input.value);
    }
  });
}
`;
