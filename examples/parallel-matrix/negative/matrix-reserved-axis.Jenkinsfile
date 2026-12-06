pipeline {
    agent any
    stages {
        stage('Reserved Axis Matrix') {
            matrix {
                axes {
                    axis {
                        name 'GITHUB_TOKEN'
                        values 'placeholder'
                    }
                }
                stages {
                    stage('Run') {
                        steps {
                            sh 'echo "Should be rejected"'
                        }
                    }
                }
            }
        }
    }
}
