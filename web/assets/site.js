// Keep section links available without JavaScript. Only narrow layouts collapse them.
const contentsButton = document.querySelector('.contents')
if (contentsButton) {
  contentsButton.hidden = false
  contentsButton.addEventListener('click', () => {
    const expanded = contentsButton.getAttribute('aria-expanded') === 'true'
    contentsButton.setAttribute('aria-expanded', String(!expanded))
  })
}

function openSection() {
  const section = document.getElementById(location.hash.slice(1))
  if (section instanceof HTMLDetailsElement) section.open = true
}
window.addEventListener('hashchange', openSection)
openSection()

// Copy commands and placeholders as written, omitting only marked explanations.
for (const button of document.querySelectorAll('.copy')) {
  const pre = button.parentElement.querySelector('pre')
  button.setAttribute('aria-live', 'polite')
  let reset
  button.addEventListener('click', async () => {
    const copy = pre.cloneNode(true)
    copy.querySelectorAll('.c, .hidden').forEach(node => node.remove())
    const text = copy.textContent.replace(/[ \t]+$/gm, '').trim()
    try {
      await navigator.clipboard.writeText(text)
      button.textContent = 'Copied'
    } catch {
      const selection = window.getSelection()
      selection.selectAllChildren(pre)
      button.textContent = 'Copy selection'
    }
    clearTimeout(reset)
    reset = setTimeout(() => { button.textContent = 'Copy' }, 2000)
  })
  button.hidden = false
}
