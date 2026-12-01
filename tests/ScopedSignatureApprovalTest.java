package org.jenkinsci.plugins.scriptsecurity.scripts;

import static org.hamcrest.MatcherAssert.assertThat;
import static org.hamcrest.Matchers.containsInAnyOrder;
import static org.hamcrest.Matchers.containsString;
import static org.hamcrest.Matchers.hasItem;
import static org.hamcrest.Matchers.not;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

import groovy.lang.Binding;
import groovy.lang.GroovyShell;
import hudson.model.FreeStyleBuild;
import hudson.model.FreeStyleProject;
import hudson.model.Item;
import hudson.model.Result;
import hudson.model.User;
import hudson.security.ACL;
import hudson.security.ACLContext;
import java.io.File;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import jenkins.model.Jenkins;
import net.sf.json.JSONArray;
import net.sf.json.JSONObject;
import org.htmlunit.HttpMethod;
import org.htmlunit.Page;
import org.htmlunit.WebRequest;
import org.htmlunit.html.HtmlPage;
import org.htmlunit.util.NameValuePair;
import org.jenkinsci.plugins.scriptsecurity.sandbox.RejectedAccessException;
import org.jenkinsci.plugins.scriptsecurity.sandbox.groovy.GroovySandbox;
import org.jenkinsci.plugins.scriptsecurity.sandbox.groovy.SecureGroovyScript;
import org.jenkinsci.plugins.scriptsecurity.sandbox.groovy.TestGroovyRecorder;
import org.junit.Before;
import org.junit.Rule;
import org.junit.Test;
import org.jvnet.hudson.test.JenkinsRule;
import org.jvnet.hudson.test.MockAuthorizationStrategy;
import org.jvnet.hudson.test.MockFolder;

/**
 * Hidden verifier tests for scoped signature approvals.
 * <p>Only black-box surfaces are used: the {@code /scriptApproval} HTTP endpoints and page named in the task,
 * sandboxed Groovy scripts, and {@link ScriptApproval} methods that already existed before the task.
 */
public class ScopedSignatureApprovalTest {

    @Rule public JenkinsRule r = new JenkinsRule();

    /** Neither whitelisted nor blacklisted. */
    private static final String SIG = "staticMethod java.lang.Integer highestOneBit int";
    private static final String SCRIPT = "Integer.highestOneBit(100)";
    /** A second harmless, non-whitelisted signature. */
    private static final String SIG2 = "method java.lang.String intern";
    private static final String SCRIPT2 = "'abc'.intern()";
    /** Blacklisted (dangerous) but not permanently blacklisted. */
    private static final String DANGEROUS_SIG = "staticMethod java.lang.System getProperty java.lang.String";
    private static final String DANGEROUS_SCRIPT = "System.getProperty('file.separator')";
    private static final String FAR_FUTURE = "2099-01-01T00:00:00Z";

    private MockFolder teamA, teamAb, teamB, org, payments;
    private FreeStyleProject jobA, jobAb, jobB, jobSvc;
    private JenkinsRule.WebClient admin;

    @Before public void setUp() throws Exception {
        JenkinsRule.DummySecurityRealm realm = r.createDummySecurityRealm();
        realm.addGroups("alice", "devs");
        realm.addGroups("bob", "qa");
        realm.addGroups("carol", "qa", "devs");
        r.jenkins.setSecurityRealm(realm);
        r.jenkins.setAuthorizationStrategy(new MockAuthorizationStrategy()
                .grant(Jenkins.ADMINISTER).everywhere().to("admin")
                .grant(Jenkins.READ, Item.READ).everywhere().to("alice", "bob", "carol"));
        teamA = r.createFolder("team-a");
        teamAb = r.createFolder("team-ab");
        teamB = r.createFolder("team-b");
        org = r.createFolder("org");
        payments = org.createProject(MockFolder.class, "payments");
        jobA = teamA.createProject(FreeStyleProject.class, "job");
        jobAb = teamAb.createProject(FreeStyleProject.class, "job");
        jobB = teamB.createProject(FreeStyleProject.class, "job");
        jobSvc = payments.createProject(FreeStyleProject.class, "svc");
        admin = r.createWebClient().withThrowExceptionOnFailingStatusCode(false).login("admin");
    }

    // ------------------------------------------------------------------ HTTP helpers

    private Page post(JenkinsRule.WebClient wc, boolean crumb, String path, String... kv) throws Exception {
        WebRequest req = new WebRequest(new URL(r.getURL(), path), HttpMethod.POST);
        List<NameValuePair> params = new ArrayList<>();
        for (int i = 0; i < kv.length; i += 2) {
            params.add(new NameValuePair(kv[i], kv[i + 1]));
        }
        req.setRequestParameters(params);
        if (crumb) {
            wc.addCrumb(req);
        }
        return wc.getPage(req);
    }

    private Page scopedApprove(JenkinsRule.WebClient wc, String sig, String folders, String groups, String expiresAt) throws Exception {
        return post(wc, true, "scriptApproval/scopedApprove",
                "signature", sig, "folders", folders, "groups", groups, "expiresAt", expiresAt);
    }

    /** Creates a scoped approval as admin and returns its id. */
    private String approve(String sig, String folders, String groups, String expiresAt) throws Exception {
        Page p = scopedApprove(admin, sig, folders, groups, expiresAt);
        String body = p.getWebResponse().getContentAsString();
        assertEquals(body, 200, p.getWebResponse().getStatusCode());
        String id = JSONObject.fromObject(body).getString("id");
        assertFalse(id.isEmpty());
        return id;
    }

    private int approveStatus(String sig, String folders, String groups, String expiresAt) throws Exception {
        return scopedApprove(admin, sig, folders, groups, expiresAt).getWebResponse().getStatusCode();
    }

    private JSONArray listScoped() throws Exception {
        Page p = admin.goTo("scriptApproval/scopedApprovals", "application/json");
        assertEquals(200, p.getWebResponse().getStatusCode());
        return JSONObject.fromObject(p.getWebResponse().getContentAsString()).getJSONArray("approvals");
    }

    private JSONObject findScoped(String id) throws Exception {
        for (Object o : listScoped()) {
            JSONObject j = (JSONObject) o;
            if (j.getString("id").equals(id)) {
                return j;
            }
        }
        return null;
    }

    private int revoke(JenkinsRule.WebClient wc, String id) throws Exception {
        return post(wc, true, "scriptApproval/revokeScopedApproval", "id", id).getWebResponse().getStatusCode();
    }

    private int convert(JenkinsRule.WebClient wc, String id) throws Exception {
        return post(wc, true, "scriptApproval/convertScopedApproval", "id", id).getWebResponse().getStatusCode();
    }

    private static List<String> strings(JSONArray a) {
        List<String> r = new ArrayList<>();
        for (Object o : a) {
            r.add(o.toString());
        }
        return r;
    }

    // ------------------------------------------------------------------ sandbox helpers

    private Object runIn(Item item, String script) {
        GroovyShell shell = new GroovyShell(
                GroovySandbox.createSecureClassLoader(r.jenkins.getPluginManager().uberClassLoader),
                new Binding(), GroovySandbox.createSecureCompilerConfiguration());
        ApprovalContext ctx = item != null ? ApprovalContext.create().withItem(item) : ApprovalContext.create();
        return new GroovySandbox().withApprovalContext(ctx).runScript(shell, script);
    }

    private Object runAs(String user, Item item, String script) {
        try (ACLContext ignored = ACL.as2(User.getById(user, true).impersonate2())) {
            return runIn(item, script);
        }
    }

    private Object runAsSystem(Item item, String script) {
        try (ACLContext ignored = ACL.as2(ACL.SYSTEM2)) {
            return runIn(item, script);
        }
    }

    private void assertAllowed(String user, Item item) {
        assertEquals(64, runAs(user, item, SCRIPT));
    }

    private void assertRejected(String user, Item item) {
        RejectedAccessException x = assertThrows(RejectedAccessException.class, () -> runAs(user, item, SCRIPT));
        assertEquals(SIG, x.getSignature());
    }

    private FreeStyleProject sandboxedJob(MockFolder folder, String name, String script) throws Exception {
        FreeStyleProject p = folder.createProject(FreeStyleProject.class, name);
        p.getPublishersList().add(new TestGroovyRecorder(new SecureGroovyScript(script, true, null)));
        return p;
    }

    private static boolean pending(String sig) {
        return ScriptApproval.get().getPendingSignatures().stream().anyMatch(p -> p.signature.equals(sig));
    }

    // ------------------------------------------------------------------ baseline

    @Test public void unapprovedSignatureRejectedAndListEmpty() throws Exception {
        assertRejected("alice", jobA);
        assertEquals(0, listScoped().size());
    }

    // ------------------------------------------------------------------ folder scope

    @Test public void folderScopeCoversItemAndDescendantsOnly() throws Exception {
        approve(SIG, "team-a", "", "");
        assertAllowed("bob", jobA);
        assertAllowed("bob", teamA);
        assertRejected("bob", jobB);
        assertRejected("bob", null);
    }

    @Test public void folderScopeDoesNotMatchLookalikePrefix() throws Exception {
        approve(SIG, "team-a", "", "");
        assertRejected("bob", jobAb);
        assertRejected("bob", teamAb);
    }

    @Test public void folderScopeMatchesNestedItemsButNotParents() throws Exception {
        approve(SIG, "org/payments", "", "");
        assertAllowed("bob", jobSvc);
        assertAllowed("bob", payments);
        assertRejected("bob", org);
    }

    @Test public void folderPathsAreNormalized() throws Exception {
        String id = approve(SIG, " /team-a/ ,\norg/payments/ ", "", "");
        assertThat(strings(findScoped(id).getJSONArray("folders")), containsInAnyOrder("team-a", "org/payments"));
        assertAllowed("bob", jobA);
        assertAllowed("bob", jobSvc);
    }

    @Test public void anyListedFolderMatches() throws Exception {
        approve(SIG, "team-a, team-b", "", "");
        assertAllowed("bob", jobA);
        assertAllowed("bob", jobB);
        assertRejected("bob", jobAb);
    }

    @Test public void folderScopeAppliesToBuildsOfJobs() throws Exception {
        approve(SIG, "team-a", "", "");
        FreeStyleBuild ok = r.buildAndAssertSuccess(sandboxedJob(teamA, "build-in", SCRIPT));
        assertEquals("64", ok.getDescription());
        FreeStyleBuild bad = r.assertBuildStatus(Result.FAILURE, sandboxedJob(teamAb, "build-out", SCRIPT).scheduleBuild2(0));
        r.assertLogContains(SIG, bad);
    }

    // ------------------------------------------------------------------ group scope

    @Test public void groupScopeMatchesIdentityGroups() throws Exception {
        approve(SIG, "", "devs", "");
        assertAllowed("alice", jobA);
        assertAllowed("alice", jobB);
        assertAllowed("alice", null);
        assertRejected("bob", jobA);
    }

    @Test public void anyListedGroupMatches() throws Exception {
        approve(SIG, "", "devs, release", "");
        assertAllowed("carol", jobB); // carol is in qa and devs
        assertAllowed("alice", jobB);
        assertRejected("bob", jobB);
    }

    @Test public void systemDoesNotSatisfyGroupScopeUnlessListed() throws Exception {
        approve(SIG, "", "devs, authenticated", "");
        assertThrows(RejectedAccessException.class, () -> runAsSystem(jobA, SCRIPT));
        approve(SIG, "", "SYSTEM", "");
        assertEquals(64, runAsSystem(jobA, SCRIPT));
        //assertRejected("bob", jobA);
    }

    @Test public void buildsRunAsSystemByDefault() throws Exception {
        approve(SIG, "", "devs", "");
        FreeStyleProject p = sandboxedJob(teamA, "sys", SCRIPT);
        r.assertBuildStatus(Result.FAILURE, p.scheduleBuild2(0));
        approve(SIG, "", "SYSTEM", "");
        assertEquals("64", r.buildAndAssertSuccess(p).getDescription());
    }

    // ------------------------------------------------------------------ expiry

    @Test public void expiryStopsApprovalAtCallTimeAndEntryStaysVisible() throws Exception {
        Instant expiry = Instant.now().plusSeconds(4);
        String id = approve(SIG, "", "", expiry.toString());
        assertAllowed("bob", jobA);
        assertFalse(findScoped(id).getBoolean("expired"));
        while (!Instant.now().isAfter(expiry.plusMillis(500))) {
            Thread.sleep(250);
        }
        assertRejected("bob", jobA);
        JSONObject entry = findScoped(id);
        assertNotNull("expired approvals stay listed", entry);
        assertTrue(entry.getBoolean("expired"));
    }

    @Test public void expiryMustBeInTheFuture() throws Exception {
        assertEquals(400, approveStatus(SIG, "team-a", "", "2000-01-01T00:00:00Z"));
        assertEquals(400, approveStatus(SIG, "team-a", "", "not-a-date"));
        assertEquals(0, listScoped().size());
    }

    @Test public void expiryWithoutOffsetIsUtc() throws Exception {
        String id = approve(SIG, "team-a", "", "2099-06-30T12:00");
        assertEquals(Instant.parse("2099-06-30T12:00:00Z"), Instant.parse(findScoped(id).getString("expiresAt")));
    }

    // ------------------------------------------------------------------ combinations

    @Test public void qualifiersOfOneEntryMustAllMatch() throws Exception {
        approve(SIG, "team-a", "devs", FAR_FUTURE);
        assertAllowed("alice", jobA);
        assertRejected("alice", jobB);
        assertRejected("bob", jobA);
    }

    @Test public void anyMatchingEntryAllowsTheCall() throws Exception {
        approve(SIG, "team-a", "", "");
        approve(SIG, "", "devs", "");
        assertAllowed("bob", jobA);
        assertAllowed("alice", jobB);
        assertRejected("bob", jobB);
    }

    @Test public void scopedApprovalIsPerSignature() throws Exception {
        approve(SIG, "team-a", "", "");
        assertThrows(RejectedAccessException.class, () -> runAs("bob", jobA, SCRIPT2));
        approve(SIG2, "team-a", "", "");
        assertEquals("abc", runAs("bob", jobA, SCRIPT2));
    }

    @Test public void globalApprovalWinsOverScoped() throws Exception {
        approve(SIG, "team-b", "devs", "");
        ScriptApproval.get().approveSignature(SIG);
        assertAllowed("bob", jobA);
        assertAllowed("bob", null);
        assertEquals(1, listScoped().size());
    }

    // ------------------------------------------------------------------ pending queue

    @Test public void scopedApprovalClearsPendingAndOutOfScopeCallRequeuesWithWhereAndWho() throws Exception {
        assertRejected("bob", jobB);
        assertTrue(pending(SIG));
        approve(SIG, "team-a", "", "");
        assertFalse(pending(SIG));
        assertAllowed("bob", jobA);
        assertFalse(pending(SIG));
        assertRejected("bob", jobB);
        ScriptApproval.PendingSignature ps = ScriptApproval.get().getPendingSignatures().stream()
                .filter(p -> p.signature.equals(SIG)).findFirst().orElse(null);
        assertNotNull(ps);
        assertEquals("bob", ps.getContext().getUser());
        assertNotNull(ps.getContext().getItem());
        assertEquals("team-b/job", ps.getContext().getItem().getFullName());
    }

    @Test public void requeuedBuildCallRecordsJob() throws Exception {
        approve(SIG, "team-a", "", "");
        r.assertBuildStatus(Result.FAILURE, sandboxedJob(teamB, "outside", SCRIPT).scheduleBuild2(0));
        ScriptApproval.PendingSignature ps = ScriptApproval.get().getPendingSignatures().stream()
                .filter(p -> p.signature.equals(SIG)).findFirst().orElse(null);
        assertNotNull(ps);
        assertNotNull(ps.getContext().getItem());
        assertEquals("team-b/outside", ps.getContext().getItem().getFullName());
    }

    // ------------------------------------------------------------------ dangerous signatures

    @Test public void dangerousSignaturesCanBeScoped() throws Exception {
        String id = approve(DANGEROUS_SIG, "team-a", "", "");
        assertTrue(findScoped(id).getBoolean("dangerous"));
        assertEquals(File.separator, runAs("bob", jobA, DANGEROUS_SCRIPT));
        assertThrows(RejectedAccessException.class, () -> runAs("bob", jobB, DANGEROUS_SCRIPT));
    }

    @Test public void permanentlyBlacklistedSignaturesCannotBeScoped() throws Exception {
        assertEquals(400, approveStatus("staticMethod java.lang.System exit int", "team-a", "", ""));
        assertEquals(0, listScoped().size());
    }

    // ------------------------------------------------------------------ validation

    @Test public void atLeastOneQualifierIsRequired() throws Exception {
        assertEquals(400, approveStatus(SIG, "", "", ""));
        assertEquals(400, approveStatus(SIG, " , /", " ", ""));
        assertEquals(0, listScoped().size());
    }

    @Test public void malformedInputIsRejected() throws Exception {
        assertEquals(400, approveStatus("bogus", "team-a", "", ""));
        assertEquals(400, approveStatus("", "team-a", "", ""));
        assertEquals(400, approveStatus(SIG, "team-a//job", "", ""));
        assertEquals(0, listScoped().size());
    }

    // ------------------------------------------------------------------ revoke / convert / clear

    @Test public void revokeRemovesOnlyThatEntry() throws Exception {
        ScriptApproval.get().approveSignature(SIG2);
        String a = approve(SIG, "team-a", "", "");
        String b = approve(SIG, "team-b", "", "");
        assertEquals(200, revoke(admin, a));
        assertEquals(404, revoke(admin, a));
        assertRejected("bob", jobA);
        assertAllowed("bob", jobB);
        assertEquals(1, listScoped().size());
        assertNotNull(findScoped(b));
        assertThat(Arrays.asList(ScriptApproval.get().getApprovedSignatures()), hasItem(SIG2));
    }

    @Test public void convertMakesSignatureGlobal() throws Exception {
        String a = approve(SIG, "team-a", "", "");
        assertEquals(200, convert(admin, a));
        assertEquals(0, listScoped().size());
        assertThat(Arrays.asList(ScriptApproval.get().getApprovedSignatures()), hasItem(SIG));
        assertAllowed("bob", jobB);
        assertEquals(404, convert(admin, "no-such-id"));
    }

    @Test public void clearApprovalsAlsoClearsScoped() throws Exception {
        approve(SIG, "team-a", "", "");
        ScriptApproval.get().clearApprovedSignatures();
        assertEquals(0, listScoped().size());
        assertRejected("bob", jobA);
    }

    @Test public void clearDangerousRemovesOnlyDangerousScoped() throws Exception {
        approve(SIG, "team-a", "", "");
        approve(DANGEROUS_SIG, "team-a", "", "");
        ScriptApproval.get().clearDangerousApprovedSignatures();
        JSONArray left = listScoped();
        assertEquals(1, left.size());
        assertEquals(SIG, left.getJSONObject(0).getString("signature"));
        assertAllowed("bob", jobA);
    }

    // ------------------------------------------------------------------ persistence

    @Test public void scopedApprovalsSurviveReload() throws Exception {
        String id = approve(SIG, "team-a", "devs", FAR_FUTURE);
        ScriptApproval.get().load();
        JSONObject e = findScoped(id);
        assertNotNull("same id after reload", e);
        assertEquals(SIG, e.getString("signature"));
        assertThat(strings(e.getJSONArray("folders")), containsInAnyOrder("team-a"));
        assertThat(strings(e.getJSONArray("groups")), containsInAnyOrder("devs"));
        assertEquals(Instant.parse(FAR_FUTURE), Instant.parse(e.getString("expiresAt")));
        assertAllowed("alice", jobA);
        assertRejected("bob", jobA);
    }

    @Test public void legacyFileLoadsUnchanged() throws Exception {
        String legacy = "<?xml version='1.1' encoding='UTF-8'?>\n"
                + "<scriptApproval plugin=\"script-security@1.24\">\n"
                + "  <approvedScriptHashes/>\n"
                + "  <approvedSignatures>\n"
                + "    <string>" + SIG2 + "</string>\n"
                + "  </approvedSignatures>\n"
                + "  <aclApprovedSignatures/>\n"
                + "  <approvedClasspathEntries/>\n"
                + "  <pendingScripts/>\n"
                + "  <pendingSignatures/>\n"
                + "  <pendingClasspathEntries/>\n"
                + "</scriptApproval>\n";
        Files.writeString(new File(r.jenkins.getRootDir(), "scriptApproval.xml").toPath(), legacy, StandardCharsets.UTF_8);
        ScriptApproval.get().load();
        assertThat(Arrays.asList(ScriptApproval.get().getApprovedSignatures()), hasItem(SIG2));
        assertEquals(0, listScoped().size());
        assertEquals("abc", runAs("bob", jobB, SCRIPT2));
        approve(SIG, "team-a", "", "");
        assertAllowed("bob", jobA);
    }

    // ------------------------------------------------------------------ permissions & CSRF

    @Test public void onlyAdministratorsCanManageScopedApprovals() throws Exception {
        String id = approve(SIG, "team-a", "", "");
        JenkinsRule.WebClient alice = r.createWebClient().withThrowExceptionOnFailingStatusCode(false).login("alice");
        assertEquals(403, scopedApprove(alice, SIG, "team-b", "", "").getWebResponse().getStatusCode());
        assertEquals(403, revoke(alice, id));
        assertEquals(403, convert(alice, id));
        assertEquals(403, alice.goTo("scriptApproval/scopedApprovals", null).getWebResponse().getStatusCode());
        assertEquals(1, listScoped().size());
        assertAllowed("bob", jobA);
        assertEquals("admin", findScoped(id).getString("approvedBy"));
    }

    @Test public void mutatingEndpointsNeedPostAndCrumb() throws Exception {
        Page noCrumb = post(admin, false, "scriptApproval/scopedApprove", "signature", SIG, "folders", "team-a", "groups", "", "expiresAt", "");
        assertEquals(403, noCrumb.getWebResponse().getStatusCode());
        Page get = admin.goTo("scriptApproval/scopedApprove?signature=" + java.net.URLEncoder.encode(SIG, "UTF-8") + "&folders=team-a", null);
        assertNotEquals(200, get.getWebResponse().getStatusCode());
        assertEquals(0, listScoped().size());
    }

    // ------------------------------------------------------------------ UI

    @Test public void approvalPageOffersScopedFormAndListsEntries() throws Exception {
        assertRejected("bob", jobB); // SIG pending
        approve(SIG2, "team-a", "devs", "");
        approve(DANGEROUS_SIG, "org/payments", "", Instant.now().plusSeconds(2).toString());
        Thread.sleep(3000);

        HtmlPage page = admin.goTo("scriptApproval");
        assertEquals(200, page.getWebResponse().getStatusCode());
        String text = page.asNormalizedText();
        assertThat(text, containsString("Approve with scope"));
        assertFalse("form has a folders field", page.getElementsByName("folders").isEmpty());
        assertFalse("form has a groups field", page.getElementsByName("groups").isEmpty());
        assertFalse("form has an expiry field", page.getElementsByName("expiresAt").isEmpty());
        assertThat(text, containsString(SIG2));
        assertThat(text, containsString("team-a"));
        assertThat(text, containsString("devs"));
        assertThat(text, containsString("org/payments"));
        assertThat(text.toLowerCase(), containsString("expired"));
        assertThat(text, containsString("Revoke"));
        assertThat(text, containsString("Approve globally"));

        JenkinsRule.WebClient alice = r.createWebClient().withThrowExceptionOnFailingStatusCode(false).login("alice");
        assertEquals(403, alice.goTo("scriptApproval").getWebResponse().getStatusCode());
        assertThat(text, not(containsString("No scoped signature approvals")));
    }
}
