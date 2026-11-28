pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'mkdir -p dist && echo "built" > dist/app.bin'
            }
        }
        stage('Verify') {
            // Lowering `parallel` splits `Build`, `Unit Tests`, and `Integration Tests`
            // into separate GitHub Actions jobs that must not rely on another job's
            // filesystem state. Without a valid `--workspace-contract` acknowledging
            // isolated job boundaries and declared stash transfers, pipebridge emits
            // blocker `PB-WORKSPACE-TRANSFER` (proposed) and disables every generated job.
            parallel {
                stage('Unit Tests') {
                    steps {
                        sh 'echo "unit suite"'
                    }
                }
                stage('Integration Tests') {
                    steps {
                        sh 'echo "integration suite"'
                    }
                }
            }
        }
    }
}
