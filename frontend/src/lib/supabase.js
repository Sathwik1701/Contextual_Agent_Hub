import { createClient } from '@supabase/supabase-js';

const supabaseUrl = (import.meta.env.VITE_SUPABASE_URL || '').trim();
const supabaseAnonKey = (import.meta.env.VITE_SUPABASE_ANON_KEY || '').trim();

export const isSupabaseConfigured = Boolean(supabaseUrl && supabaseAnonKey);

export const supabase = isSupabaseConfigured
  ? createClient(supabaseUrl, supabaseAnonKey, {
      auth: {
        persistSession: true,
        autoRefreshToken: true,
        detectSessionInUrl: true,
      },
    })
  : null;

let activeAccessToken = null;
let refreshInFlightPromise = null;

export function setActiveAccessToken(token) {
  activeAccessToken = token || null;
}

export async function getAccessToken() {
  if (activeAccessToken) return activeAccessToken;
  if (!supabase) return null;
  const { data, error } = await supabase.auth.getSession();
  if (error) return null;
  const token = data?.session?.access_token || null;
  activeAccessToken = token;
  return token;
}

export async function tryRefreshAccessToken() {
  if (!supabase) {
    return { token: null, sessionInvalid: true };
  }
  if (refreshInFlightPromise) {
    return refreshInFlightPromise;
  }
  refreshInFlightPromise = (async () => {
    try {
      const { data, error } = await supabase.auth.refreshSession();
      const freshToken = data?.session?.access_token || null;
      if (freshToken) {
        activeAccessToken = freshToken;
        return { token: freshToken, sessionInvalid: false };
      }
      const status = error?.status;
      const isAuthRejection = Boolean(error && (status === 400 || status === 401 || status === 403));
      return { token: null, sessionInvalid: isAuthRejection || !data?.session };
    } catch (err) {
      return { token: null, sessionInvalid: false };
    } finally {
      refreshInFlightPromise = null;
    }
  })();
  return refreshInFlightPromise;
}
