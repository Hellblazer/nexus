-- Planted bodies for P41DropMoveStep2LegsIntegrationTest#theScanSeesAliasQualifiedReferencesOnly. Never executed: the test parses this text.
-- planted_qualified names the dropped column through the alias c; planted_bare names it bare, which the alias-qualified scan does not see.
CREATE OR REPLACE FUNCTION nexus.planted_qualified(p_tenant text)
 RETURNS SETOF text
 LANGUAGE sql
AS $function$
    SELECT c.collection FROM nexus.chunks c WHERE c.tenant_id = p_tenant
$function$;

CREATE OR REPLACE FUNCTION nexus.planted_bare(p_tenant text)
 RETURNS SETOF text
 LANGUAGE sql
AS $function$
    SELECT collection FROM nexus.chunks WHERE tenant_id = p_tenant
$function$;
