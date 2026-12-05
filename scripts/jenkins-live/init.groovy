import com.cloudbees.hudson.plugins.folder.Folder
import com.cloudbees.hudson.plugins.folder.properties.AuthorizationMatrixProperty as FolderAuthMatrixProperty
import com.cloudbees.hudson.plugins.folder.properties.FolderCredentialsProvider
import com.cloudbees.jenkins.plugins.sshcredentials.impl.BasicSSHUserPrivateKey
import com.cloudbees.plugins.credentials.CredentialsProvider
import com.cloudbees.plugins.credentials.CredentialsScope
import com.cloudbees.plugins.credentials.SystemCredentialsProvider
import com.cloudbees.plugins.credentials.domains.Domain
import com.cloudbees.plugins.credentials.impl.UsernamePasswordCredentialsImpl
import hudson.model.FreeStyleProject
import hudson.model.Item
import hudson.security.AuthorizationMatrixProperty
import hudson.security.HudsonPrivateSecurityRealm
import hudson.security.ProjectMatrixAuthorizationStrategy
import hudson.util.Secret
import jenkins.model.Jenkins
import jenkins.security.ApiTokenProperty
import org.jenkinsci.plugins.matrixauth.inheritance.NonInheritingStrategy
import org.jenkinsci.plugins.plaincredentials.impl.FileCredentialsImpl
import org.jenkinsci.plugins.plaincredentials.impl.StringCredentialsImpl
import groovy.json.JsonOutput
import java.nio.file.Files
import java.nio.file.Paths
import java.nio.file.attribute.PosixFilePermissions

def j = Jenkins.get()
def bootstrapDir = Paths.get("/var/jenkins_bootstrap")
Files.createDirectories(bootstrapDir)

// 1. Security realm and users (synthetic runtime credentials, never logged)
def realm = new HudsonPrivateSecurityRealm(false)
def adminUser = realm.createAccount("admin", UUID.randomUUID().toString())
def discovererUser = realm.createAccount("discoverer", UUID.randomUUID().toString())
j.setSecurityRealm(realm)

def adminToken = adminUser.getProperty(ApiTokenProperty).tokenStore.generateNewToken("pipebridge-live-admin")
def discToken = discovererUser.getProperty(ApiTokenProperty).tokenStore.generateNewToken("pipebridge-live-disc")

def strategy = new ProjectMatrixAuthorizationStrategy()
strategy.add(Jenkins.ADMINISTER, "admin")
strategy.add(Jenkins.READ, "discoverer")
j.setAuthorizationStrategy(strategy)

// 2. Root system credentials (global '_' domain and custom 'prod-deploy' domain)
def sysStore = SystemCredentialsProvider.getInstance()
def globalDomain = Domain.global()
def prodDomain = new Domain("prod-deploy", "Production deploy domain", [])
sysStore.getDomainCredentialsMap().put(prodDomain, [])

def addCred = { domain, cred ->
    sysStore.addCredentials(domain, cred)
}

addCred(globalDomain, new StringCredentialsImpl(
    CredentialsScope.GLOBAL, "deploy-token", "Root deployment token", Secret.fromString("secret-val-" + UUID.randomUUID())
))
addCred(globalDomain, new StringCredentialsImpl(
    CredentialsScope.GLOBAL, "existing-deploy-token", "Colliding normalized name token", Secret.fromString("secret-val-" + UUID.randomUUID())
))
addCred(globalDomain, new StringCredentialsImpl(
    CredentialsScope.GLOBAL, "shared-api-key", "Root-level shared API key", Secret.fromString("secret-val-" + UUID.randomUUID())
))
addCred(globalDomain, new StringCredentialsImpl(
    CredentialsScope.GLOBAL, "domain-dup-id", "Global domain duplicate ID", Secret.fromString("secret-val-" + UUID.randomUUID())
))
addCred(globalDomain, new UsernamePasswordCredentialsImpl(
    CredentialsScope.GLOBAL, "docker-hub", "Container registry service account", "registry-user", "secret-val-" + UUID.randomUUID()
))
addCred(globalDomain, new FileCredentialsImpl(
    CredentialsScope.GLOBAL, "kubeconfig-file", "Synthetic kubeconfig file", "kubeconfig.yaml",
    com.cloudbees.plugins.credentials.SecretBytes.fromBytes(("apiVersion: v1\n# secret-val-" + UUID.randomUUID()).getBytes("UTF-8"))
))
addCred(globalDomain, new BasicSSHUserPrivateKey(
    CredentialsScope.GLOBAL, "ssh-deploy-key", "Synthetic SSH key",
    new BasicSSHUserPrivateKey.DirectEntryPrivateKeySource("-----BEGIN SYNTHETIC KEY-----\nsecret-val-" + UUID.randomUUID() + "\n-----END SYNTHETIC KEY-----"),
    null, "Synthetic SSH deploy key"
))
addCred(prodDomain, new StringCredentialsImpl(
    CredentialsScope.GLOBAL, "domain-dup-id", "Prod domain duplicate ID", Secret.fromString("secret-val-" + UUID.randomUUID())
))
sysStore.save()

// 3. Folders, restricted sub-folder, empty folder, and target job
def teamA = j.createProject(Folder.class, "team-a")
def teamAMatrix = new FolderAuthMatrixProperty()
teamAMatrix.add(Item.READ, "discoverer")
teamAMatrix.add(CredentialsProvider.VIEW, "discoverer")
teamA.addProperty(teamAMatrix)
def teamAProp = new FolderCredentialsProvider.FolderCredentialsProperty([])
teamA.addProperty(teamAProp)
teamAProp.getStore().addCredentials(globalDomain, new StringCredentialsImpl(
    CredentialsScope.GLOBAL, "folder-secret", "Team A folder-scoped secret", Secret.fromString("secret-val-" + UUID.randomUUID())
))
teamAProp.getStore().addCredentials(globalDomain, new StringCredentialsImpl(
    CredentialsScope.GLOBAL, "shared-api-key", "Team A override for shared API key", Secret.fromString("secret-val-" + UUID.randomUUID())
))
teamA.save()

def restrictedSub = teamA.createProject(Folder.class, "restricted-sub")
def restrictedProp = new FolderCredentialsProvider.FolderCredentialsProperty([])
restrictedSub.addProperty(restrictedProp)
restrictedProp.getStore().addCredentials(globalDomain, new StringCredentialsImpl(
    CredentialsScope.GLOBAL, "restricted-only-secret", "Restricted folder secret", Secret.fromString("secret-val-" + UUID.randomUUID())
))
// Non-inheriting matrix: discoverer has Item.DISCOVER only (no Item.READ / CredentialsProvider.VIEW) -> HTTP 403
def matrixProp = new FolderAuthMatrixProperty()
matrixProp.setInheritanceStrategy(new NonInheritingStrategy())
matrixProp.add(Item.READ, "admin")
matrixProp.add(Item.CONFIGURE, "admin")
matrixProp.add(CredentialsProvider.VIEW, "admin")
matrixProp.add(Item.DISCOVER, "discoverer")
restrictedSub.addProperty(matrixProp)
restrictedSub.save()

teamA.createProject(Folder.class, "empty-folder").save()
teamA.createProject(FreeStyleProject.class, "deploy-app").save()

j.save()

// Write owner-only auth files for the validation harness
def writeAuth = { filename, username, token ->
    def p = bootstrapDir.resolve(filename)
    Files.writeString(p, JsonOutput.prettyPrint(JsonOutput.toJson([username: username, api_token: token])) + "\n")
    Files.setPosixFilePermissions(p, PosixFilePermissions.fromString("rw-------"))
}
writeAuth("admin-auth.json", "admin", adminToken.plainValue)
writeAuth("discoverer-auth.json", "discoverer", discToken.plainValue)
Files.writeString(bootstrapDir.resolve("ready"), "ok\n")
println("Pipebridge live validation Jenkins bootstrap complete.")
