// Example for the Gin route-validation task only. Keep outside the checkout.
package gin_test

import (
	"github.com/gin-gonic/gin"
	"net/http/httptest"
	"testing"
)

func TestWorkflowEscapedColonAfterPrefixSplit(t *testing.T) {
	for _, tc := range [][2]string{
		{"/a\\:one", "/a\\:two"},
		{"/a\\:x/:z", "/a\\:x:a"},
	} {
		build := func() *gin.Engine {
			e := gin.New()
			e.GET(tc[0], func(*gin.Context) {})
			e.GET("/a\\", func(*gin.Context) {})
			return e
		}
		ref := build()
		ref.GET(tc[1], func(*gin.Context) {})
		e := build()
		for i := 0; i < 2; i++ {
			if err := e.CheckRoute("GET", tc[1]); err != nil {
				t.Errorf("GET %q unexpected validation error %v", tc[1], err)
			}
			proposed := gin.RouteMeta{Method: "GET", Path: tc[1]}
			got := e.ValidateRoutes([]gin.RouteMeta{proposed, proposed})
			if len(got) != 2 || got[0] != nil || got[1] == nil || len(e.Routes()) != 2 {
				t.Errorf("wrong batch state for %q", tc[1])
			}
			if i == 0 {
				e.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest("GET", "/", nil))
			}
		}
	}
}
