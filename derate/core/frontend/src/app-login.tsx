import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource/ibm-plex-sans/400.css'
import '@fontsource/ibm-plex-sans/500.css'
import '@fontsource/ibm-plex-mono/400.css'
import '@fontsource/ibm-plex-mono/500.css'
import '../../../../.omp/design/tokens/tokens.css'
import './styles/base.css'
import './styles/derate.css'
import './styles/appPresentation.css'
import { AppGate } from './app-gate/AppGate'

createRoot(document.getElementById('root')!).render(<StrictMode><AppGate /></StrictMode>)
