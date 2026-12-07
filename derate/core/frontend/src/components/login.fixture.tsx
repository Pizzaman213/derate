// Mounted presentation fixture only; no coordinator authentication or real credentials.
import { createRoot } from 'react-dom/client'
import '@fontsource/ibm-plex-sans/400.css'
import '@fontsource/ibm-plex-sans/500.css'
import '@fontsource/ibm-plex-mono/400.css'
import '../../../../../.omp/design/tokens/tokens.css'
import '../styles/base.css'
import '../styles/derate.css'
import { LoginForm, LoginPage } from './LoginForm'
const admin = new URLSearchParams(window.location.search).has('admin')
if (admin) {
  createRoot(document.getElementById('root')!).render(
    <LoginPage title="Sign in" description="Sign in to manage this derate instance.">
      <LoginForm onLogin={async () => { throw new Error('Fixture refusal') }}
        refusalOf={(error) => ({ message: (error as Error).message, until: null })} />
    </LoginPage>)
} else {
  // Exercise the production standalone entry, including cosmetic theme startup.
  void import('../app-login')
}
