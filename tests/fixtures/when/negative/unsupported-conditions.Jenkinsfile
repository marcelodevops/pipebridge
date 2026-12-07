pipeline {
    agent any
    stages {
        stage('Branch Gate') {
            when {
                beforeAgent true
                branch 'main'
            }
            steps {
                sh 'echo branch'
            }
        }
        stage('Tag And PR') {
            when {
                anyOf {
                    tag 'v*'
                    changeRequest()
                    expression { return env.BUILD_NUMBER == '1' }
                }
            }
            steps {
                sh 'echo deferred'
            }
        }
    }
}
