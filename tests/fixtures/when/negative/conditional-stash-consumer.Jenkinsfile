pipeline {
    agent any
    environment {
        BUILD_IT = 'true'
    }
    stages {
        stage('Conditional Produce') {
            when {
                environment name: 'BUILD_IT', value: 'true'
            }
            steps {
                sh 'echo artifact > out.txt'
                stash name: 'cond-art', includes: 'out.txt'
            }
        }
        stage('Unconditional Consume') {
            steps {
                unstash 'cond-art'
                sh 'cat out.txt'
            }
        }
    }
}
