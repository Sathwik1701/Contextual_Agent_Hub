import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { setUnauthorizedHandler } from '../api/client';
import { isSupabaseConfigured, setActiveAccessToken, supabase } from '../lib/supabase';

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [session, setSession] = useState(null);
  const [loading, setLoading] = useState(isSupabaseConfigured);

  useEffect(() => {
    if (!supabase) {
      setActiveAccessToken(null);
      setLoading(false);
      return undefined;
    }

    let mounted = true;

    supabase.auth
      .getSession()
      .then(({ data }) => {
        if (mounted) {
          const nextSession = data?.session || null;
          setActiveAccessToken(nextSession?.access_token || null);
          setSession(nextSession);
          setLoading(false);
        }
      })
      .catch(() => {
        if (mounted) {
          setActiveAccessToken(null);
          setSession(null);
          setLoading(false);
        }
      });

    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((_event, nextSession) => {
      if (mounted) {
        setActiveAccessToken(nextSession?.access_token || null);
        setSession(nextSession || null);
        setLoading(false);
      }
    });

    return () => {
      mounted = false;
      subscription?.unsubscribe();
    };
  }, []);

  const signIn = useCallback(async (email, password) => {
    if (!supabase) {
      throw new Error('Supabase Auth is not configured. Add VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY.');
    }
    const { data, error } = await supabase.auth.signInWithPassword({ email, password });
    if (error) throw error;
    if (data?.session?.access_token) {
      setActiveAccessToken(data.session.access_token);
      setSession(data.session);
    }
    return data;
  }, []);

  const signUp = useCallback(async (email, password) => {
    if (!supabase) {
      throw new Error('Supabase Auth is not configured. Add VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY.');
    }
    const { data, error } = await supabase.auth.signUp({ email, password });
    if (error) throw error;
    if (data?.session?.access_token) {
      setActiveAccessToken(data.session.access_token);
      setSession(data.session);
    }
    return data;
  }, []);

  const signOut = useCallback(async () => {
    setActiveAccessToken(null);
    if (!supabase) {
      setSession(null);
      return;
    }
    await supabase.auth.signOut().catch(() => {});
    setSession(null);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      signOut();
    });
    return () => setUnauthorizedHandler(null);
  }, [signOut]);

  return (
    <AuthContext.Provider
      value={{
        session,
        user: session?.user || null,
        loading,
        isConfigured: isSupabaseConfigured,
        signIn,
        signUp,
        signOut,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider');
  return ctx;
}
