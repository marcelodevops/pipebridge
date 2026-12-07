pipeline {
    agent any
    environment {
        RUN_MIDDLE = 'no'
    }
    stages {
        stage('First') {
            steps {
                sh 'echo first'
            }
        }
        stage('Middle') {
            when {
                environment name: 'RUN_MIDDLE', value: 'yes'
            }
            steps {
                sh 'echo middle-should-skip'
            }
        }
        stage('Third') {
            steps {
                sh 'echo third-still-eligible'
            }
        }
    }
}
