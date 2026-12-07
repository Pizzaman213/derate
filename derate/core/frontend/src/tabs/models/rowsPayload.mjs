// The live rows verifier must distinguish a valid empty Hub search from an
// HTTP failure or an unexpected success envelope, before deriving any rows.
export async function rowsPayload(response, search = false) {
  if (!response.ok) throw new Error(`${response.url || 'row payload'} -> ${response.status}`)
  const payload = await response.json()
  if (search && !Array.isArray(payload?.results)) {
    throw new Error('model search did not return a results array')
  }
  return payload
}
