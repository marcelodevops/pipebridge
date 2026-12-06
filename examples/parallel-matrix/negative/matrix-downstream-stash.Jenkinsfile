pipeline {
    agent any
    stages {
        stage('Build Matrix') {
            matrix {
                axes {
                    axis {
                        name 'TARGET'
                        values 'amd64', 'arm64'
                    }
                }
                stages {
                    stage('Compile') {
                        steps {
                            sh 'mkdir -p out && echo "${TARGET}" > out/artifact.txt'
                            stash name: 'matrix-out', includes: 'out/**'
                        }
                    }
                }
            }
        }
        stage('Package') {
            steps {
                unstash 'matrix-out'
                sh 'cat out/artifact.txt'
            }
        }
    }
}
