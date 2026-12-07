import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './index.css'

// Apply the persisted theme before first paint to avoid a flash.
try {
  localStorage.removeItem('trdomode-demo-v1') // pre-backend demo state (orders now live on the server)
  const saved = JSON.parse(localStorage.getItem('trdomode-ui-v2') ?? 'null')
  document.documentElement.classList.toggle('dark', (saved?.state?.theme ?? 'dark') === 'dark')
} catch {
  document.documentElement.classList.add('dark')
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
