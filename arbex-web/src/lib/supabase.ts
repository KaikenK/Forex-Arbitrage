import { createClient } from '@supabase/supabase-js'

// Supabase is optional. Without NEXT_PUBLIC_SUPABASE_URL / _ANON_KEY the client points at a
// placeholder, so the app (including `next build`, which prerenders /login) still works and
// sign-in calls fail with a network error instead of crashing the build at import time.
export const supabaseConfigured = Boolean(process.env.NEXT_PUBLIC_SUPABASE_URL && process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY)

const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL || 'http://127.0.0.1:54321'
const supabaseAnonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY || 'not-configured'

export const supabase = createClient(supabaseUrl, supabaseAnonKey)
