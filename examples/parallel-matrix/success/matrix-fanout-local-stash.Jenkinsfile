pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'mkdir -p dist && echo "artifact-payload" > dist/app.txt'
                stash name: 'dist-bin', includes: 'dist/**'
            }
        }
        stage('Cross-Matrix') {
            failFast false
            matrix {
                axes {
                    axis {
                        name 'PY'
                        values '3.10', 'true', 'null'
                    }
                    axis {
                        name 'OS'
                        values 'ubuntu-latest', 'macos-latest'
                    }
                }
                excludes {
                    exclude {
                        axis {
                            name 'PY'
                            values 'null'
                        }
                        axis {
                            name 'OS'
                            values 'macos-latest'
                        }
                    }
                }
                stages {
                    stage('Prepare Cell') {
                        steps {
                            unstash 'dist-bin'
                            sh 'echo "${PY}-${OS}" > cell-local.txt'
                            stash name: 'cell-local', includes: 'cell-local.txt'
                        }
                    }
                    stage('Verify Cell') {
                        steps {
                            sh 'rm -f cell-local.txt'
                            unstash 'cell-local'
                            sh 'cat dist/app.txt cell-local.txt'
                        }
                    }
                }
            }
        }
    }
}
