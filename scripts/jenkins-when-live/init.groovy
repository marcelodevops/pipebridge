import hudson.security.FullControlOnceLoggedInAuthorizationStrategy
import hudson.security.HudsonPrivateSecurityRealm
import jenkins.model.Jenkins
import jenkins.security.ApiTokenProperty
import org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition
import org.jenkinsci.plugins.workflow.job.WorkflowJob
import groovy.json.JsonOutput
import java.nio.file.Files
import java.nio.file.Paths
import java.nio.file.attribute.PosixFilePermissions

def j = Jenkins.get()
j.setNumExecutors(2)

def bootstrapDir = Paths.get("/var/jenkins_bootstrap")
Files.createDirectories(bootstrapDir)

def realm = new HudsonPrivateSecurityRealm(false)
def adminUser = realm.createAccount("admin", UUID.randomUUID().toString())
j.setSecurityRealm(realm)

def adminToken = adminUser.getProperty(ApiTokenProperty).tokenStore.generateNewToken("pipebridge-when-ref")
def strategy = new FullControlOnceLoggedInAuthorizationStrategy()
strategy.setAllowAnonymousRead(false)
j.setAuthorizationStrategy(strategy)

def semanticsScript = '''\
pipeline {
    agent any
    environment {
        EMPTY_VAR = ''
        LITERAL_FALSE = 'false'
        LITERAL_ZERO = '0'
        LITERAL_TRUE = 'true'
        LITERAL_NULL = 'null'
        LOWER_CASE_VAR = 'ExactCase'
        OVERRIDE_VAR = 'pipeline_val'
        RUN_SKIP = 'no'
    }
    stages {
        stage('PrepareRuntimeVar') {
            steps {
                script { env.RUNTIME_VAR = 'before' }
                echo 'MARKER_PREPARE_RUNTIME'
            }
        }
        stage('UnsetMatchesEmpty') {
            when { environment name: 'UNSET_VAR', value: '' }
            steps { echo 'MARKER_UNSET_IS_EMPTY' }
        }
        stage('EmptyMatchesEmpty') {
            when { environment name: 'EMPTY_VAR', value: '' }
            steps { echo 'MARKER_EMPTY_IS_EMPTY' }
        }
        stage('UnsetNotNullLiteral') {
            when { environment name: 'UNSET_VAR', value: 'null' }
            steps { echo 'MARKER_UNSET_IS_NULL' }
        }
        stage('EmptyNotNullLiteral') {
            when { environment name: 'EMPTY_VAR', value: 'null' }
            steps { echo 'MARKER_EMPTY_IS_NULL' }
        }
        stage('CaseInsensitiveNameExactValue') {
            when { environment name: 'lower_case_var', value: 'ExactCase' }
            steps { echo 'MARKER_CASE_NAME_EXACT_VALUE' }
        }
        stage('CaseSensitiveValueMismatch') {
            when { environment name: 'LOWER_CASE_VAR', value: 'exactcase' }
            steps { echo 'MARKER_CASE_VALUE_MISMATCH' }
        }
        stage('LiteralScalars') {
            when {
                allOf {
                    environment name: 'LITERAL_FALSE', value: 'false'
                    environment name: 'LITERAL_ZERO', value: '0'
                    environment name: 'LITERAL_TRUE', value: 'true'
                    environment name: 'LITERAL_NULL', value: 'null'
                }
            }
            steps { echo 'MARKER_LITERAL_SCALARS' }
        }
        stage('CombinatorsAndImplicitAllOf') {
            when {
                environment name: 'LITERAL_TRUE', value: 'true'
                anyOf {
                    environment name: 'MISSING', value: 'x'
                    not { environment name: 'RUN_SKIP', value: 'yes' }
                }
            }
            steps { echo 'MARKER_COMBINATORS' }
        }
        stage('StageEnvOverridesPipelineEnv') {
            when { environment name: 'OVERRIDE_VAR', value: 'stage_val' }
            environment {
                OVERRIDE_VAR = 'stage_val'
            }
            steps { echo 'MARKER_STAGE_OVERRIDE' }
        }
        stage('SkippedFalseStage') {
            when { environment name: 'RUN_SKIP', value: 'yes' }
            steps { echo 'MARKER_SKIPPED_FALSE_STAGE' }
        }
        stage('AfterSkippedStage') {
            steps { echo 'MARKER_AFTER_SKIPPED_STAGE' }
        }
        stage('OneTimeMutation') {
            when { environment name: 'RUNTIME_VAR', value: 'before' }
            steps {
                script { env.RUNTIME_VAR = 'after' }
                echo 'MARKER_ONETIME_STEP2_RAN'
            }
        }
        stage('AfterMutationSeesNewValue') {
            when { environment name: 'RUNTIME_VAR', value: 'before' }
            steps { echo 'MARKER_AFTER_MUTATION_OLD' }
        }
    }
}
'''

def parallelMatrixScript = '''\
pipeline {
    agent any
    environment {
        RUN_BRANCH = 'no'
        SKIP_INNER = '0'
    }
    stages {
        stage('Fanout') {
            parallel {
                stage('BranchSkipped') {
                    when { environment name: 'RUN_BRANCH', value: 'yes' }
                    steps { echo 'MARKER_BRANCH_SKIPPED' }
                }
                stage('BranchActive') {
                    when { environment name: 'RUN_BRANCH', value: 'no' }
                    steps { echo 'MARKER_BRANCH_ACTIVE' }
                }
            }
        }
        stage('AfterFanout') {
            steps { echo 'MARKER_AFTER_FANOUT' }
        }
        stage('MatrixBuild') {
            matrix {
                axes {
                    axis {
                        name 'TARGET'
                        values 'linux', 'mac', 'true', 'null'
                    }
                }
                stages {
                    stage('OnlyLinux') {
                        when { environment name: 'TARGET', value: 'linux' }
                        steps { echo "MARKER_MATRIX_ONLYLINUX_${env.TARGET}" }
                    }
                    stage('AlwaysInner') {
                        when { not { environment name: 'SKIP_INNER', value: '1' } }
                        steps { echo "MARKER_MATRIX_ALWAYS_${env.TARGET}" }
                    }
                }
            }
        }
    }
}
'''

def upsertPipeline = { String name, String scriptText ->
    def existing = j.getItem(name)
    if (existing != null) {
        existing.delete()
    }
    def job = j.createProject(WorkflowJob.class, name)
    job.setDefinition(new CpsFlowDefinition(scriptText, true))
    job.save()
}

upsertPipeline("when-semantics-and-isolation", semanticsScript)
upsertPipeline("when-parallel-and-matrix", parallelMatrixScript)
j.save()

def authFile = bootstrapDir.resolve("auth.json")
Files.write(authFile, JsonOutput.toJson([
    admin: [username: "admin", token: adminToken.plainValue]
]).getBytes("UTF-8"))
Files.setPosixFilePermissions(authFile, PosixFilePermissions.fromString("rw-------"))
Files.write(bootstrapDir.resolve("ready"), "ok\n".getBytes("UTF-8"))
