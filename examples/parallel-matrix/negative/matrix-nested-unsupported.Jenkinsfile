pipeline {
    agent any
    stages {
        stage('Nested Unsupported Matrix') {
            matrix {
                axes {
                    axis {
                        name 'OS'
                        values 'ubuntu-latest'
                    }
                }
                stages {
                    stage('Inner') {
                        agent any
                        steps {
                            sh 'echo "inner agent"'
                        }
                    }
                }
            }
        }
    }
}
