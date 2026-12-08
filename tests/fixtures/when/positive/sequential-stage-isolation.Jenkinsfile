pipeline {
    agent any
    environment {
        RUN_MIDDLE = 'no'
    }
    stages {
        stage('First') {
            steps {
                sh 'echo "STAGE_VAR=from-runtime" >> "$GITHUB_ENV"'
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
            environment {
                STAGE_VAR = 'from-stage'
            }
            when {
                environment name: 'STAGE_VAR', value: 'from-runtime'
            }
            steps {
                sh 'test "$STAGE_VAR" = from-stage && echo third-still-eligible'
            }
        }
    }
}
