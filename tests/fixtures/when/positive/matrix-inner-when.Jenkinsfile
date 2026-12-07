pipeline {
    agent any
    stages {
        stage('Matrix Test') {
            matrix {
                axes {
                    axis {
                        name 'TARGET'
                        values 'alpha', 'beta'
                    }
                }
                stages {
                    stage('Conditional Cell') {
                        when {
                            environment name: 'TARGET', value: 'beta'
                        }
                        steps {
                            sh 'echo "running beta cell"'
                        }
                    }
                }
            }
        }
    }
}
