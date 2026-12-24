-- Field inspection project only. The existing public SELECT and results
-- policies stay in place. Restrictive policies narrow the existing grants.
BEGIN;
ALTER TABLE public.tasks ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS minslab_admin_insert ON public.tasks;
CREATE POLICY minslab_admin_insert ON public.tasks AS RESTRICTIVE FOR INSERT TO anon, authenticated
  WITH CHECK (encode(sha256(convert_to(coalesce(
      nullif(current_setting('request.headers', true), '')::json ->> 'x-minslab-field-admin', ''
    ), 'UTF8')), 'hex') = 'a87a9729af4ca15c18d4fe52d52bae9888df8feaaf054390fb45114033e72c21');
DROP POLICY IF EXISTS minslab_admin_update ON public.tasks;
CREATE POLICY minslab_admin_update ON public.tasks AS RESTRICTIVE FOR UPDATE TO anon, authenticated
  USING (encode(sha256(convert_to(coalesce(
      nullif(current_setting('request.headers', true), '')::json ->> 'x-minslab-field-admin', ''
    ), 'UTF8')), 'hex') = 'a87a9729af4ca15c18d4fe52d52bae9888df8feaaf054390fb45114033e72c21')
  WITH CHECK (encode(sha256(convert_to(coalesce(
      nullif(current_setting('request.headers', true), '')::json ->> 'x-minslab-field-admin', ''
    ), 'UTF8')), 'hex') = 'a87a9729af4ca15c18d4fe52d52bae9888df8feaaf054390fb45114033e72c21');
DROP POLICY IF EXISTS minslab_admin_delete ON public.tasks;
CREATE POLICY minslab_admin_delete ON public.tasks AS RESTRICTIVE FOR DELETE TO anon, authenticated
  USING (encode(sha256(convert_to(coalesce(
      nullif(current_setting('request.headers', true), '')::json ->> 'x-minslab-field-admin', ''
    ), 'UTF8')), 'hex') = 'a87a9729af4ca15c18d4fe52d52bae9888df8feaaf054390fb45114033e72c21');
ALTER TABLE public.assets ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS minslab_admin_insert ON public.assets;
CREATE POLICY minslab_admin_insert ON public.assets AS RESTRICTIVE FOR INSERT TO anon, authenticated
  WITH CHECK (encode(sha256(convert_to(coalesce(
      nullif(current_setting('request.headers', true), '')::json ->> 'x-minslab-field-admin', ''
    ), 'UTF8')), 'hex') = 'a87a9729af4ca15c18d4fe52d52bae9888df8feaaf054390fb45114033e72c21');
DROP POLICY IF EXISTS minslab_admin_update ON public.assets;
CREATE POLICY minslab_admin_update ON public.assets AS RESTRICTIVE FOR UPDATE TO anon, authenticated
  USING (encode(sha256(convert_to(coalesce(
      nullif(current_setting('request.headers', true), '')::json ->> 'x-minslab-field-admin', ''
    ), 'UTF8')), 'hex') = 'a87a9729af4ca15c18d4fe52d52bae9888df8feaaf054390fb45114033e72c21')
  WITH CHECK (encode(sha256(convert_to(coalesce(
      nullif(current_setting('request.headers', true), '')::json ->> 'x-minslab-field-admin', ''
    ), 'UTF8')), 'hex') = 'a87a9729af4ca15c18d4fe52d52bae9888df8feaaf054390fb45114033e72c21');
DROP POLICY IF EXISTS minslab_admin_delete ON public.assets;
CREATE POLICY minslab_admin_delete ON public.assets AS RESTRICTIVE FOR DELETE TO anon, authenticated
  USING (encode(sha256(convert_to(coalesce(
      nullif(current_setting('request.headers', true), '')::json ->> 'x-minslab-field-admin', ''
    ), 'UTF8')), 'hex') = 'a87a9729af4ca15c18d4fe52d52bae9888df8feaaf054390fb45114033e72c21');
COMMIT;
