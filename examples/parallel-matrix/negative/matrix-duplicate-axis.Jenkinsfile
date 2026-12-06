pipeline {
    agent any
    stages {
        stage('Duplicate Axis Matrix') {
            matrix {
                axes {
                    axis {
                        name 'OS'
                        values 'ubuntu-latest'
                    }
                    axis {
                        name 'os'
                        values 'macos-latest'
                    }
                }
                stages {
                    stage('Run') {
                        steps {
                            sh 'echo "duplicate"'
                        }
                    }
                }
            }
        }
    }
}
