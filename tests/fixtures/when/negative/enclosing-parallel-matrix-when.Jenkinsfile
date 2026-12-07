pipeline {
    agent any
    environment {
        RUN_FANOUT = 'true'
    }
    stages {
        stage('Enclosing Parallel') {
            when {
                environment name: 'RUN_FANOUT', value: 'true'
            }
            parallel {
                stage('Branch A') {
                    steps {
                        sh 'echo a'
                    }
                }
            }
        }
        stage('Enclosing Matrix') {
            when {
                environment name: 'RUN_FANOUT', value: 'true'
            }
            matrix {
                axes {
                    axis {
                        name 'ENV'
                        values 'dev'
                    }
                }
                stages {
                    stage('Cell') {
                        steps {
                            sh 'echo cell'
                        }
                    }
                }
            }
        }
    }
}
